"""feed2exec output plugin for scout-fetch.sh: the echo line plus its feed and date.

scout-fetch.sh swaps a lens's `output = feed2exec.plugins.echo` for this module
(on PYTHONPATH from this directory) so each new item prints as

    <feed section name> TAB <item epoch seconds> TAB <echo line>

where the echo line is what feed2exec.plugins.echo prints (the `args`,
placeholders filled, each shell-quoted), then the item's own feed summary as
`summary=<text>` and its first category as `category=<name>` when the feed gives
them, so a reader can judge a launch the title alone does not show. The feed name and date let
scout_order.py put every feed newest first and cap it, whatever order the feed
itself lists its items in. feed2exec's normalize() always sets
`updated_parsed` (a time.struct_time, or a float timestamp when the item has no
parseable date), so the date never crashes a run the way an absent
`{item.published}` placeholder does.

In catch-up mode it prints nothing: the item is only recorded as seen.
"""

from __future__ import annotations

import calendar
import html
import re
import shlex
import time

_CONTROL = re.compile(r"[\t\r\n\v\f]+")
_TAG = re.compile(r"<[^>]*>")
# every C0/C1 control character, including the ones _CONTROL turns into spaces
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
SUMMARY_MAX = 200


def clean(text, limit=None) -> str:
    """Text for one line: tags dropped, entities decoded, controls to spaces, trimmed."""
    if not isinstance(text, str):
        return ""
    text = html.unescape(_TAG.sub(" ", text))
    text = " ".join(_CONTROLS.sub(" ", text).split())
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def category(item) -> str:
    """The first category's term, or "" when the feed gives none or an odd shape."""
    tags = item.get("tags") if item else None
    if not isinstance(tags, (list, tuple)) or not tags:
        return ""
    first = tags[0]
    term = first.get("term") if hasattr(first, "get") else first
    return clean(term)


def epoch(item) -> int:
    stamp = item.get("updated_parsed") if item else None
    if isinstance(stamp, time.struct_time):
        return calendar.timegm(stamp)
    try:
        return int(float(stamp))
    except (TypeError, ValueError):
        return 0


def output(*args, feed=None, item=None, **kwargs):
    feed = feed or {}
    if feed.get("catchup"):
        return True
    # one item, one line: a tab or newline inside a title would split it
    line = " ".join(shlex.quote(_CONTROL.sub(" ", a)) for a in args)
    extra = [
        f"{key}={value}"
        for key, value in (
            ("summary", clean(item.get("summary") if item else None, SUMMARY_MAX)),
            ("category", category(item)),
        )
        if value
    ]
    line = " ".join([line, *(shlex.quote(e) for e in extra)])
    print(f"{feed.get('name', '')}\t{epoch(item)}\t{line}", flush=True)
    return True
