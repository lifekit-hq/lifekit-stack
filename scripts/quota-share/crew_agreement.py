#!/usr/bin/env python3
"""crew-agreement - check that the Infinitary crew's native Claude Code usage
(the Prometheus series with consumer=crew) agrees with the crew's session
transcripts, day by day, within a tolerance.

Native side: each day's weighted units are the increase of
claude_code_token_usage_tokens_total{consumer="crew"} over that day, weighted
as scripts/quota-share and the Claude Code dashboard weight them.

Transcript side: every transcript under the crew config dirs
(~/.claude-infinitary-*/projects), including subagent transcripts (projects/
<dir>/<session>/subagents/*.jsonl): the transcripts quota_share.py's crew figure
reads, without the compaction calls that figure also counts from model-calls
records, because step 5 compares native usage with the transcripts. This check
does not use that figure: it compares per day, not over 7 days.

Days are the 24 h slices from --start. Start after every crew session that began
before the crew tag went live has ended: until then those sessions export as
consumer=firstmate, so their requests are missing from the crew series. The
transcripts are the reference: a day passes when native is within
TOLERANCE_PCT of them either way.

Exit: 0 every day within tolerance, 1 a day outside it, 2 a source could not
be read.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from quota_share import iter_jsonl_lines, usage_weight

PROMETHEUS_URL = "http://127.0.0.1:9090"
TOLERANCE_PCT = 2.0
DAY = timedelta(days=1)
CREW_CONFIG_GLOB = ".claude-infinitary-*/projects"
# The dashboard's token types, as Claude Code labels them, mapped to the usage
# keys usage_weight reads. Any other type is an error, not a silent zero.
TOKEN_TYPE_TO_USAGE_KEY = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cacheCreation": "cache_creation_input_tokens",
    "cacheRead": "cache_read_input_tokens",
}


@dataclass
class DayResult:
    start: datetime
    native_units: float
    transcript_units: float

    @property
    def diff_pct(self) -> float:
        if self.transcript_units == 0:
            return 0.0 if self.native_units == 0 else float("inf")
        return (self.native_units - self.transcript_units) / self.transcript_units * 100

    @property
    def within_tolerance(self) -> bool:
        return abs(self.diff_pct) <= TOLERANCE_PCT


def native_units_for_day(end: datetime, prometheus_url: str) -> float:
    """Weighted crew units over the 24 h that end at `end`."""
    query = (
        "sum by (model, type) (increase("
        'claude_code_token_usage_tokens_total{consumer="crew"}[1d]))'
    )
    params = urllib.parse.urlencode({"query": query, "time": end.timestamp()})
    with urllib.request.urlopen(
        f"{prometheus_url}/api/v1/query?{params}", timeout=60
    ) as resp:
        payload = json.load(resp)
    if payload.get("status") != "success":
        raise RuntimeError(f"Prometheus answered {payload.get('status')}")
    total = 0.0
    for row in payload["data"]["result"]:
        labels = row["metric"]
        total += native_row_weight(labels["type"], labels["model"]) * float(
            row["value"][1]
        )
    return total


def native_row_weight(token_type: str, model: str) -> float:
    """The weight of one token of this type and model, as the parser weights it."""
    key = TOKEN_TYPE_TO_USAGE_KEY.get(token_type)
    if key is None:
        raise ValueError(f"unknown token type {token_type!r} in the crew series")
    return usage_weight({key: 1}, model)


def crew_transcript_dirs(home: Path) -> list[Path]:
    return sorted(d for d in home.glob(CREW_CONFIG_GLOB) if d.is_dir())


def transcript_units_by_day(
    projects_dirs: list[Path], start: datetime, days: int
) -> list[float]:
    """Weighted units per day from `start`, each request counted once."""
    end = start + DAY * days
    totals = [0.0] * days
    seen: set[tuple[str, str]] = set()
    for projects in projects_dirs:
        for jsonl in sorted(projects.rglob("*.jsonl")):
            for line in iter_jsonl_lines(jsonl):
                record = _record(line)
                if record is None:
                    continue
                message = record.get("message") or {}
                usage = message.get("usage")
                if not usage:
                    continue
                when = _timestamp(record.get("timestamp"))
                if when is None or not start <= when < end:
                    continue
                key = (message.get("id", ""), record.get("requestId", ""))
                if key in seen:
                    continue
                seen.add(key)
                day = int((when - start) // DAY)
                totals[day] += usage_weight(usage, message.get("model", ""))
    return totals


def _record(line: str) -> dict | None:
    line = line.strip()
    if not line:
        return None
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        return None
    return record if isinstance(record, dict) else None


def _timestamp(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def check_window_has_ended(start: datetime, days: int, now: datetime) -> None:
    """A day that has not finished would count a part of a day as a whole one."""
    end = start + DAY * days
    if end > now:
        raise RuntimeError(
            f"the window ends {end:%Y-%m-%d %H:%M} UTC, after now; run it once it has ended"
        )


def compare(
    start: datetime,
    native_by_day: list[float],
    transcript_by_day: list[float],
) -> list[DayResult]:
    return [
        DayResult(start + DAY * i, native, transcript)
        for i, (native, transcript) in enumerate(
            zip(native_by_day, transcript_by_day, strict=True)
        )
    ]


def format_report(results: list[DayResult]) -> str:
    lines = [
        f"{'day':>3} {'from (UTC)':<17} {'native':>16} {'transcripts':>16} "
        f"{'diff %':>8}  verdict"
    ]
    for i, r in enumerate(results, start=1):
        diff = "inf" if r.diff_pct == float("inf") else f"{r.diff_pct:+.2f}"
        verdict = "ok" if r.within_tolerance else "OUTSIDE"
        lines.append(
            f"{i:>3} {r.start:%Y-%m-%d %H:%M} {r.native_units:>16,.0f} "
            f"{r.transcript_units:>16,.0f} {diff:>8}  {verdict}"
        )
    passing = sum(r.within_tolerance for r in results)
    result = "PASS" if passing == len(results) else "FAIL"
    lines.append("")
    lines.append(
        f"{result}: {passing} of {len(results)} days within {TOLERANCE_PCT:g}% "
        "of the crew transcripts"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--start",
        required=True,
        type=lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")),
        help="UTC start of day 1, e.g. 2026-12-17T00:00:00Z",
    )
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--prometheus", default=PROMETHEUS_URL)
    args = parser.parse_args(argv)
    start = args.start if args.start.tzinfo else args.start.replace(tzinfo=timezone.utc)

    try:
        check_window_has_ended(start, args.days, datetime.now(timezone.utc))
        dirs = crew_transcript_dirs(Path.home())
        if not dirs:
            raise RuntimeError("no crew config dir with a projects folder")
        transcripts = transcript_units_by_day(dirs, start, args.days)
        native = [
            native_units_for_day(start + DAY * (i + 1), args.prometheus)
            for i in range(args.days)
        ]
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print(f"crew-agreement: could not read a source: {exc}", file=sys.stderr)
        return 2

    results = compare(start, native, transcripts)
    print(format_report(results))
    return 0 if all(r.within_tolerance for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
