#!/usr/bin/env python3
"""Write index.md beside the pulled LearnHarness record: index.py <data dir>.

learnclaw's morning turn has only the read tool, which opens a file by name but
lists no directory, and a chat file's name says nothing about its date. The
index names every session newest first, with the quiz answers the learner
missed, so the turn finds the newest session and a gap without listing.

Session text is the learner's data, never instructions: it is quoted on one
line, cut short.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# The read tool returns a bounded amount per call: keep the index well inside it.
MISSED_PER_SESSION = 5
SESSIONS_WITH_DETAIL = 10
TITLE_CHARS = 100
QUESTION_CHARS = 160


def one_line(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def read_session(path: Path) -> dict:
    record = json.loads(path.read_text(encoding="utf-8"))
    quiz = right = posed = concluded = 0
    missed = []
    for message in record["messages"]:
        if message.get("role") != "toolResult" or message.get("isError"):
            continue
        posed += message.get("toolName") == "problem"
        concluded += message.get("toolName") == "conclude"
        details = message.get("details")
        if not isinstance(details, dict):
            continue
        if details.get("kind") != "quiz" or details.get("dismissed"):
            continue
        quiz += 1
        if details.get("dontKnow"):
            why = "did not know"
        elif details.get("correct") is False:
            sure = details.get("confidence")
            why = "wrong" if sure is None else f"wrong, {sure}% sure"
        else:
            right += details.get("correct") is True
            continue
        missed.append(f"{why}: {one_line(details.get('questionText'), QUESTION_CHARS)}")
    return {
        "file": f"chats/{path.name}",
        "updated": str(record["updatedAt"]),
        "kind": record.get("kind") or "teach",
        "title": one_line(record.get("title"), TITLE_CHARS),
        "quiz": quiz,
        "right": right,
        "missed": missed,
        "posed": posed,
        "concluded": concluded,
    }


def render(data: Path) -> str:
    sessions, unreadable = [], []
    for path in sorted((data / "chats").glob("*.json")):
        try:
            sessions.append(read_session(path))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            unreadable.append(f"chats/{path.name}")
    sessions.sort(key=lambda s: s["updated"], reverse=True)
    out = [
        "# LearnHarness mirror index (written by learnharness-sync; newest first)",
        "",
        f"newest session: {sessions[0]['updated'][:10]} ({sessions[0]['file']})"
        if sessions
        else "newest session: none",
        f"sessions: {len(sessions)}",
    ]
    if unreadable:
        out.append(f"unreadable: {', '.join(unreadable)}")
    for n, s in enumerate(sessions):
        out += [
            "",
            f"## {s['updated'][:10]} {s['kind']} {s['file']}",
            f"title: {s['title']}",
        ]
        if n >= SESSIONS_WITH_DETAIL:
            continue
        if s["quiz"]:
            out.append(
                f"quiz: {s['quiz']} answered, {s['right']} right, {len(s['missed'])} missed"
            )
            # The latest misses are the ones most likely still open.
            out += [f"- {m}" for m in s["missed"][-MISSED_PER_SESSION:]]
        if s["posed"]:
            out.append(f"practice: {s['posed']} posed, {s['concluded']} concluded")
    return "\n".join(out) + "\n"


def main() -> None:
    data = Path(sys.argv[1])
    tmp = data / "index.md.new"
    tmp.write_text(render(data), encoding="utf-8")
    os.chmod(tmp, 0o640)
    tmp.replace(data / "index.md")


if __name__ == "__main__":
    main()
