#!/usr/bin/env python3
"""Tests for scripts/quota-share/crew_agreement.py (runbook step 5 for crew).

Intent (the 2026-12-23 ask): crew's native usage agrees with the crew's
transcripts within 2% each day, and the check reads subagent transcripts too
(as quota_share.py's crew figure does since f664e148). Covers the pure logic
only: the day slicing, dedup, weights, tolerance and the ended-window guard.
Nothing here calls Prometheus.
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


def _record(msg_id, request_id, model, when, **usage):
    return json.dumps(
        {
            "message": {"id": msg_id, "model": model, "usage": usage},
            "requestId": request_id,
            "timestamp": when.isoformat().replace("+00:00", "Z"),
        }
    )


class ToleranceTests(unittest.TestCase):
    def _day(self, native, transcript):
        return crew_agreement.DayResult(START, native, transcript)

    def test_within_two_percent_passes_on_either_side(self):
        self.assertTrue(self._day(101.5, 100.0).within_tolerance)
        self.assertTrue(self._day(98.5, 100.0).within_tolerance)

    def test_beyond_two_percent_fails_on_either_side(self):
        self.assertFalse(self._day(102.5, 100.0).within_tolerance)
        self.assertFalse(self._day(97.5, 100.0).within_tolerance)

    def test_usage_with_no_transcript_fails(self):
        self.assertFalse(self._day(5.0, 0.0).within_tolerance)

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
        self.projects = self.home / ".claude-infinitary-4a1c096b" / "projects"
        session_dir = self.projects / "-home-denys-worktree"
        session_dir.mkdir(parents=True)
        self.session = session_dir / "s1.jsonl"
        self.subagent = session_dir / "s1" / "subagents" / "agent-1.jsonl"
        self.subagent.parent.mkdir(parents=True)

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
                        "m0",
                        "r0",
                        "claude-sonnet-5-5",
                        START - timedelta(seconds=1),
                        input_tokens=999,
                    ),
                    # Day 1: 100 input tokens of Sonnet = 100 units.
                    _record("m1", "r1", "claude-sonnet-5-5", day0, input_tokens=100),
                    # The same API response written again on a later line: once.
                    _record("m1", "r1", "claude-sonnet-5-5", day0, input_tokens=100),
                    # After the window's two days: not counted.
                    _record(
                        "m9",
                        "r9",
                        "claude-sonnet-5-5",
                        START + timedelta(days=2),
                        input_tokens=999,
                    ),
                ]
            )
        )
        # Subagent request on day 2: 10 output tokens of Opus = 50 * 5/3 units.
        self.subagent.write_text(
            _record("m2", "r2", "claude-opus-5-5", day1, output_tokens=10) + "\n"
        )
        totals = crew_agreement.transcript_units_by_day([self.projects], START, days=2)
        self.assertAlmostEqual(totals[0], 100.0)
        self.assertAlmostEqual(totals[1], 50 * 5 / 3)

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
        results = crew_agreement.compare(
            START, native_by_day=[100.0, 110.0], transcript_by_day=[100.0, 100.0]
        )
        report = crew_agreement.format_report(results)
        self.assertIn("FAIL: 1 of 2 days within 2% of the crew transcripts", report)


if __name__ == "__main__":
    unittest.main()
