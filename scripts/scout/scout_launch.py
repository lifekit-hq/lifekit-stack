"""Same-day launch message for scout-fetch.sh: one notify-relay envelope per run, no model turn.

    scout_launch.py send <candidates dir> <sent file> <today>
        Looks at the candidate files of <today> and the two days before it, picks
        the launches not yet in <sent file>, posts one envelope for them and
        appends their links to <sent file> only when the relay accepted it. A
        relay failure exits 1 and leaves them unsent, so the next run offers them
        again. With no <sent file> yet (the first run after the deploy) every
        launch in the files older than <today> is recorded as sent without a
        message: only a launch fetched from then on reaches the owner.
    scout_launch.py dry-run <candidates file>...
        Prints the envelope the launches in those files would send; posts nothing
        and reads or writes no state.

A launch is a candidate line whose source tag is web:openai-news and whose
category is Product or Release, or whose source tag is web:openai-news or
web:claude-articles and whose title starts with "Introducing" or "Meet". The
envelope follows docs/message-format.md (level info, source scout) and goes
through scripts/ledger-persona/drift-alert.py's transport (docker exec into
notify-relay); DOCKER overrides the docker binary (tests).
"""

from __future__ import annotations

import importlib.util
import json
import shlex
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
WINDOW_DAYS = 3  # today plus the two days before: how long a failed send is retried
BULLET_MAX = 150
LINKS_MAX = 3  # the envelope's own limit
LAUNCHES_MAX = 10  # more than this are named in the headline's count only
HEADLINE_MAX = 300  # the relay refuses 800; a lock screen shows far less
PRODUCT_CATEGORIES = {"product", "release"}
LAUNCH_PREFIXES = ("introducing", "meet")


def parse(line: str) -> dict | None:
    """`lens TAB tag link title [summary=...] [category=...]` as a dict, or None when malformed."""
    lens, _, rest = line.partition("\t")
    try:
        words = shlex.split(rest)
    except ValueError:
        return None
    if len(words) < 3:
        return None
    item = {
        "lens": lens,
        "tag": words[0],
        "link": words[1],
        "title": words[2],
        "summary": "",
        "category": "",
    }
    for extra in words[3:]:
        key, _, value = extra.partition("=")
        if key in ("summary", "category"):
            item[key] = value
    return item


def is_launch(item: dict) -> bool:
    tag, title = item["tag"], item["title"].lower()
    if tag == "web:openai-news" and item["category"].lower() in PRODUCT_CATEGORIES:
        return True
    return tag in ("web:openai-news", "web:claude-articles") and title.startswith(
        LAUNCH_PREFIXES
    )


def launches(text: str) -> list[dict]:
    found = (parse(line) for line in text.splitlines() if line.strip())
    return [item for item in found if item and is_launch(item)]


def cost(char: str, quoted: bool) -> int:
    """Characters `char` counts against the relay's limit: it counts after HTML escaping."""
    return {"&": 5, "<": 4, ">": 4, '"': 6 if quoted else 1}.get(char, 1)


def clip(text: str, limit: int, quoted: bool = False) -> str:
    """`text` cut with … so its escaped length (docs/message-format.md rule 6) is within `limit`."""
    if sum(cost(c, quoted) for c in text) <= limit:
        return text
    out, used = "", 1  # the … counts 1
    for char in text:
        used += cost(char, quoted)
        if used > limit:
            break
        out += char
    return out.rstrip() + "…"


def bullet(item: dict) -> str:
    text = f"{item['title']}: {item['summary']}" if item["summary"] else item["title"]
    return "• " + clip(text, BULLET_MAX)


def envelope(found: list[dict]) -> dict:
    shown = found[:LAUNCHES_MAX]
    titles = "; ".join(item["title"] for item in shown)
    if len(found) > len(shown):
        titles += f"; and {len(found) - len(shown)} more"
    head = "new launch: " if len(found) == 1 else f"{len(found)} new launches: "
    return {
        "level": "info",
        "source": "scout",
        "subject": "launches",
        "headline": clip(head + titles, HEADLINE_MAX),
        "body": "\n".join(bullet(item) for item in shown),
        "links": [
            {
                "text": clip(item["title"], 100),
                "url": clip(item["link"], 500, quoted=True),
            }
            for item in shown[:LINKS_MAX]
        ],
    }


def window(cand: Path, today: str) -> list[Path]:
    day = date.fromisoformat(today)
    files = [
        cand / f"{day - timedelta(days=n)}.txt" for n in range(WINDOW_DAYS - 1, -1, -1)
    ]
    return [f for f in files if f.is_file()]


def post(env: dict) -> None:
    spec = importlib.util.spec_from_file_location(
        "drift_alert", HERE.parent / "ledger-persona" / "drift-alert.py"
    )
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    transport.post(env)


def send(cand_dir: str, sent_file: str, today: str) -> int:
    sent_path = Path(sent_file)
    files = window(Path(cand_dir), today)
    seen: set[str] = set()
    if sent_path.exists():
        seen = set(sent_path.read_text().split())
    else:
        older = [f for f in files if f.stem < today]
        seen = {i["link"] for f in older for i in launches(f.read_text())}
        sent_path.write_text("".join(f"{link}\n" for link in sorted(seen)))
    pending: list[dict] = []
    for f in files:
        for item in launches(f.read_text()):
            if item["link"] not in seen:
                seen.add(item["link"])
                pending.append(item)
    if not pending:
        return 0
    try:
        post(envelope(pending))
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as err:
        print(
            f"scout-launch: relay did not take the message, retried next run: {err}",
            file=sys.stderr,
        )
        return 1
    with sent_path.open("a") as fh:
        fh.writelines(f"{item['link']}\n" for item in pending)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "send":
        return send(argv[1], argv[2], argv[3])
    if len(argv) >= 2 and argv[0] == "dry-run":
        found = [i for f in argv[1:] for i in launches(Path(f).read_text())]
        if not found:
            print("no launch: nothing would be sent")
            return 0
        print(json.dumps(envelope(found), indent=2, ensure_ascii=False))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
