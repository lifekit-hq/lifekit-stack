#!/usr/bin/env python3
"""Tests for scripts/quota-share/crew_agreement.py (runbook step 5 for crew).

Intent (the 2026-12-23 ask): crew's native usage agrees with the crew's
transcripts within 2% each day, and the check reads subagent transcripts too
(as quota_share.py's crew figure does since f664e148). Since native also counts
the compaction calls Claude Code keeps outside the transcripts, the check counts
them from model-calls records, as the crew figure does. Covers the pure logic
only: the day slicing, dedup, weights, tolerance and the ended-window guard.
Nothing here calls Prometheus. Day figures are real readings from the week of
2026-12-16 to 12-23 on the production host.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import crew_agreement  # noqa: E402

START = datetime(2026, 12, 17, 0, 0, 0, tzinfo=timezone.utc)
SESSION_ID = "7c1e2a4b-0d3f-4e5a-9b6c-8d7e6f5a4b3c"
CWD = "/srv/worktrees/task-1"
# Token readings from real crew requests: a session's, a subagent's and a
# compaction call's.
SESSION_USAGE = {
    "input_tokens": 2,
    "output_tokens": 407,
    "cache_creation_input_tokens": 29033,
    "cache_read_input_tokens": 6733,
}
SUBAGENT_USAGE = {
    "input_tokens": 2,
    "output_tokens": 360,
    "cache_creation_input_tokens": 13318,
    "cache_read_input_tokens": 0,
}
COMPACT_USAGE = {
    "input_tokens": 2297,
    "output_tokens": 5878,
    "cache_creation_input_tokens": 412,
    "cache_read_input_tokens": 300014,
}


def _stamp(when):
    return when.isoformat().replace("+00:00", "Z")


def _record(msg_id, request_id, model, when, usage, **extra):
    return json.dumps(
        {
            "type": "assistant",
            "message": {
                "id": msg_id,
                "model": model,
                "role": "assistant",
                "usage": usage,
            },
            "requestId": request_id,
            "cwd": CWD,
            "sessionId": SESSION_ID,
            "timestamp": _stamp(when),
            **extra,
        }
    )


def _compaction_call(model, request_id, sent_at, came_at, usage):
    """A compaction call as Claude Code records it: the `sent` record names
    the model, the prompt record follows it, and the `came` record carries the
    request id and usage."""
    common = {
        "cwd": CWD,
        "sessionId": SESSION_ID,
        "isSidechain": True,
        "agentId": "model-calls",
        "entrypoint": "infinitary",
        "version": "2.1.348",
    }
    records = [
        {
            **common,
            "type": "attachment",
            "uuid": "6b9ba47a-520f-4995-a120-7c6ad879c7b4",
            "parentUuid": None,
            "timestamp": _stamp(sent_at),
            "attachment": {
                "type": "model_call",
                "source": "compact",
                "sent": {"model": model, "max_tokens": 128000},
            },
        },
        {
            **common,
            "type": "user",
            "uuid": "2d1fd034-8e92-409a-acc5-93cf469bff9b",
            "parentUuid": "6b9ba47a-520f-4995-a120-7c6ad879c7b4",
            "timestamp": _stamp(sent_at),
            "isMeta": True,
            "message": {"role": "user", "content": "Summarize the conversation."},
        },
        {
            **common,
            "type": "attachment",
            "uuid": "1f0e6a55-3f2c-4b7e-9d41-2c8a7b6e5d10",
            "parentUuid": "2d1fd034-8e92-409a-acc5-93cf469bff9b",
            "timestamp": _stamp(came_at),
            "attachment": {
                "type": "model_call",
                "source": "compact",
                "came": {
                    "requestId": request_id,
                    "stop_reason": "end_turn",
                    "isAborted": False,
                    "isAnswered": True,
                    "usage": usage,
                },
            },
        },
    ]
    return "".join(json.dumps(r) + "\n" for r in records)


class ToleranceTests(unittest.TestCase):
    def _day(self, native, transcript):
        return crew_agreement.DayResult(START, native, transcript)

    def test_within_two_percent_passes_on_either_side(self):
        # +1.997% and -1.94%
        self.assertTrue(self._day(13_404_178, 13_141_767).within_tolerance)
        self.assertTrue(self._day(92_487_702, 94_320_693).within_tolerance)

    def test_beyond_two_percent_fails_on_either_side(self):
        # +2.86% and -2.85%
        self.assertFalse(self._day(7_495_326, 7_286_725).within_tolerance)
        self.assertFalse(self._day(35_548_116, 36_590_199).within_tolerance)

    def test_usage_with_no_transcript_fails(self):
        self.assertFalse(self._day(141_770, 0.0).within_tolerance)

    def test_no_usage_on_either_side_passes(self):
        self.assertTrue(self._day(0.0, 0.0).within_tolerance)


class NativeWeightTests(unittest.TestCase):
    def test_opus_output_uses_output_weight_and_opus_multiplier(self):
        # 5 per output token, x5/3 for Opus: 10 tokens -> 50 * 5/3
        self.assertAlmostEqual(
            crew_agreement.native_row_weight("output", "claude-opus-5-5"),
            5 * 5 / 3,
        )

    def test_haiku_input_uses_one_third(self):
        self.assertAlmostEqual(
            crew_agreement.native_row_weight("input", "claude-haiku-5-5"), 1 / 3
        )

    def test_sonnet_cache_read_uses_point_one(self):
        self.assertAlmostEqual(
            crew_agreement.native_row_weight("cacheRead", "claude-sonnet-5-5"), 0.1
        )

    def test_unknown_token_type_is_an_error_not_a_zero(self):
        with self.assertRaises(ValueError):
            crew_agreement.native_row_weight("thinking", "claude-sonnet-5-5")


class TranscriptDayTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.projects = self.home / ".claude-infinitary-acct" / "projects"
        session_dir = self.projects / "-srv-worktrees-task-1"
        session_dir.mkdir(parents=True)
        self.session = session_dir / f"{SESSION_ID}.jsonl"
        subagents = session_dir / SESSION_ID / "subagents"
        self.subagent = subagents / "agent-a1b2c3d4e5f6a7b8c.jsonl"
        self.model_calls = subagents / "model-calls" / "calls.jsonl.record"
        self.model_calls.parent.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_slices_days_from_start_and_counts_subagents_once(self):
        day0 = START + timedelta(hours=5)
        day1 = START + timedelta(days=1, hours=2)
        self.session.write_text(
            "\n".join(
                [
                    # Before the window: not counted.
                    _record(
                        "msg_01Before",
                        "req_01Before",
                        "claude-sonnet-5-5",
                        START - timedelta(seconds=1),
                        SUBAGENT_USAGE,
                    ),
                    # Day 1, Sonnet.
                    _record(
                        "msg_01Sess",
                        "req_01Sess",
                        "claude-sonnet-5-5",
                        day0,
                        SESSION_USAGE,
                    ),
                    # The same API response written again on a later line: once.
                    _record(
                        "msg_01Sess",
                        "req_01Sess",
                        "claude-sonnet-5-5",
                        day0,
                        SESSION_USAGE,
                    ),
                    # After the window's two days: not counted.
                    _record(
                        "msg_01After",
                        "req_01After",
                        "claude-sonnet-5-5",
                        START + timedelta(days=2),
                        SUBAGENT_USAGE,
                    ),
                ]
            )
        )
        # A subagent request on day 2, Opus.
        self.subagent.write_text(
            _record(
                "msg_01Sub",
                "req_01Sub",
                "claude-opus-5-5",
                day1,
                SUBAGENT_USAGE,
                isSidechain=True,
                agentId="a1b2c3d4e5f6a7b8c",
            )
            + "\n"
        )
        totals = crew_agreement.transcript_units_by_day([self.projects], START, days=2)
        self.assertAlmostEqual(totals[0], 2 + 5 * 407 + 1.25 * 29033 + 0.1 * 6733)
        self.assertAlmostEqual(totals[1], (2 + 5 * 360 + 1.25 * 13318) * 5 / 3)

    def test_counts_a_compaction_call_on_its_day_with_its_model(self):
        # Native counts compaction calls; their usage is only in model-calls
        # records. The call is sent before midnight and answered after it.
        self.session.write_text(
            _record(
                "msg_01Sess",
                "req_01Sess",
                "claude-sonnet-5-5",
                START + timedelta(hours=5),
                SESSION_USAGE,
            )
            + "\n"
        )
        self.model_calls.write_text(
            _compaction_call(
                "claude-opus-5-5",
                "req_01Compact",
                sent_at=START + timedelta(days=1, seconds=-40),
                came_at=START + timedelta(days=1, seconds=12),
                usage=COMPACT_USAGE,
            )
        )
        totals = crew_agreement.transcript_units_by_day([self.projects], START, days=2)
        self.assertAlmostEqual(totals[0], 2 + 5 * 407 + 1.25 * 29033 + 0.1 * 6733)
        self.assertAlmostEqual(
            totals[1], (2297 + 5 * 5878 + 1.25 * 412 + 0.1 * 300014) * 5 / 3
        )

    def test_only_crew_config_dirs_are_read(self):
        other = self.home / ".claude" / "projects"
        other.mkdir(parents=True)
        (self.home / ".claude-infinitary-empty").mkdir()
        dirs = crew_agreement.crew_transcript_dirs(self.home)
        self.assertEqual(dirs, [self.projects])


class WindowTests(unittest.TestCase):
    def test_a_window_that_has_not_ended_is_refused(self):
        now = START + timedelta(days=6, hours=8)
        with self.assertRaises(RuntimeError):
            crew_agreement.check_window_has_ended(START, 7, now)

    def test_a_window_that_has_ended_is_allowed(self):
        now = START + timedelta(days=7, minutes=1)
        crew_agreement.check_window_has_ended(START, 7, now)


class ReportTests(unittest.TestCase):
    def test_report_counts_days_within_tolerance(self):
        # +0.83% and -4.01%
        results = crew_agreement.compare(
            START,
            native_by_day=[101_704_316, 2_367_776],
            transcript_by_day=[100_870_585, 2_466_596],
        )
        report = crew_agreement.format_report(results)
        self.assertIn("FAIL: 1 of 2 days within 2% of the crew transcripts", report)


if __name__ == "__main__":
    unittest.main()
