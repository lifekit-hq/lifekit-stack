"""Print one line naming the live standing intents that end within N days.

Read by the Sunday review (scripts/cron/messages/sunday-review-intents-block.md)
so the owner can say "renew". The store reader is watch.py's `live_intents`, the
one reader of the intents stores (OpenClaw ships no CLI or gateway method that
lists them, and a scheduled run cannot call the `intent` tool).

    ending.py [--days 7] [--now <epoch ms>] [--state <dir>]

Prints nothing when no live intent ends in the window; exits 1 when a store
cannot be read, so the review skips the line instead of saying there are none.
"""

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

# The deploy installs watch.py in the gates folder, not beside this copy.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append("/home/node/.openclaw/gates/watch-list")
import watch  # noqa: E402

DAY_MS = 86_400_000


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--now", type=int, default=None, help="epoch ms, for tests")
    ap.add_argument("--state", type=Path, default=watch.STATE)
    args = ap.parse_args()
    now_ms = args.now if args.now is not None else int(time.time() * 1000)
    try:
        items = watch.live_intents(args.state, now_ms)
    except watch.Fault as e:
        print(f"cannot read the intents store: {e}", file=sys.stderr)
        return 1
    soon = [i for i in items if i["until"] <= now_ms + args.days * DAY_MS]
    if not soon:
        return 0
    parts = [
        f"{watch.short(i['text'], 80)} ({i['agent']}, until"
        f" {datetime.fromtimestamp(i['until'] / 1000, watch.TZ):%a %d %b})"
        for i in soon
    ]
    print(f"Intents ending this week: {'; '.join(parts)}. Say 'renew' to keep one.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
