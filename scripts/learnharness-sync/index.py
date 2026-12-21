#!/usr/bin/env python3
"""Write index.json beside the pulled LearnHarness record: index.py <data dir>.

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
    listed = []
    for n, s in enumerate(sessions):
        item = {
            "date": s["updated"][:10],
            "kind": s["kind"],
            "file": s["file"],
            "title": s["title"],
        }
        if n < SESSIONS_WITH_DETAIL:
            if s["quiz"]:
                item["quiz_answered"] = s["quiz"]
                item["quiz_right"] = s["right"]
                # The latest misses are the ones most likely still open.
                item["missed"] = s["missed"][-MISSED_PER_SESSION:]
            if s["posed"]:
                item["practice_posed"] = s["posed"]
                item["practice_concluded"] = s["concluded"]
        listed.append(item)
    index = {
        "about": "written by learnharness-sync; sessions newest first",
        "newest_session": listed[0]["date"] if listed else None,
        "sessions": listed,
        "unreadable": unreadable,
    }
    return json.dumps(index, ensure_ascii=False, indent=1) + "\n"


def main() -> None:
    data = Path(sys.argv[1])
    tmp = data / "index.json.new"
    tmp.write_text(render(data), encoding="utf-8")
    os.chmod(tmp, 0o640)
    tmp.replace(data / "index.json")


if __name__ == "__main__":
    main()
