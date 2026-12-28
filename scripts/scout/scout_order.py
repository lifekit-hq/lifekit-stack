"""Helpers for scout-fetch.sh: which feeds to seed, and the order and cap of a lens's items.

    scout_order.py seed <ini> <db> <dir>     the lens config cut to its sections
                                             not seen yet (first sighting: to be
                                             caught up), each fetched here and
                                             its url pointed at the copy saved in
                                             <dir>; a section whose fetch is not
                                             an HTTP 2xx feed is left out and
                                             listed in <dir>/failed
    scout_order.py config <ini> <db>         the config cut to its other sections,
                                             echo output swapped for scout_echo
    scout_order.py seeded <seed ini> <ini> <db>
                                             record the sections of <seed ini> as
                                             seen, at their url in <ini>
    scout_order.py order <lens> <budget> <overflow file>
        stdin: scout_echo lines (<feed> TAB <epoch> TAB <echo line>)
        stdout: candidate lines (<lens> TAB <echo line>), grouped by feed in
        config order, each feed newest first, at most <budget> in all

    scout_order.py quiet <ini> <state tsv> <today> <days> <cand dir> <legacy 0|1>
        stdin: the run's scout_echo lines. Updates the lens's feed state (see
        below) and prints one `<feed> TAB <last new item or added date>` line per
        feed quiet for <days> days and not yet reported
    scout_order.py quiet-sent <state tsv> <feed> <today>
                                             mark that feed's alert as sent

Feed state (<state tsv>, one row per feed of the lens): feed TAB added TAB
last-new TAB reported TAB url. `added` is the day the feed first appeared in the
lens config at `url`; `last-new` the last day it yielded an item; `reported` the
day its quiet alert was confirmed, cleared when the feed yields again. A feed is
quiet when today is at least <days> past the later of the two dates. A section
whose url changed under the same name is another feed: its row starts again as
a new source's, added today with neither other date. A row from before urls
were kept (four columns) cannot tell whether its url changed since, so it keeps
its dates and takes the url the section has now. A lens with a
database but no state yet (legacy: <legacy> 1) takes its feeds' dates from the
candidates files, whose lines start with the feed's source tag: the latest file
with a tagged line is both its added and its last-new day; a feed with none is
added today.

A section is seen when it has a row in feedcache or `scout_seeded` and
`scout_urls` records it at the url it has now. `seeded` records each section a
catch-up took in, in both tables, with the lens's url (not the local copy's),
so a feed caught up while still empty is not caught up again when it first
publishes. A section whose url changed under the same name is not seen and is
caught up again like a new source: feed2exec's feedcache keys items by section
name alone, so the new feed's back catalogue would otherwise count as new
items. A seen section with no `scout_urls` row (a database from before urls
were recorded) is seen at any url, and `seed` records its current url. The
three tables live in the lens database, so deleting it resets them all.
feed2exec parses whatever body a server answers, error pages included, so
`seed` checks the answer itself: only a 2xx body that feedparser reads as a feed
(an empty one counts) is caught up and then recorded; anything else stays unseen
and is tried again on the next run. A 429, 500, 502, 503 or 504 answer is a
server asking to be tried later, so `seed` asks again after each wait in
SCOUT_SEED_RETRY_WAITS (seconds, default 10 and 60) before it gives the section
up for the run. `seed` and `config` print nothing when no section qualifies.
`order` shares the budget fairly: a feed with fewer items than its share keeps
them all and the rest is split among the larger feeds, so one big feed can never
crowd out a small one. What does not fit is appended to the overflow file (feed2exec has
already marked it seen; nothing is dropped silently).
"""

from __future__ import annotations

import configparser
import http.client
import io
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

ECHO = "feed2exec.plugins.echo"
PLUGIN = "scout_echo"
SEEDED = "scout_seeded"
URLS = "scout_urls"
# The answers that say "try later". A timeout is not among them: each try may
# take the full 60 s, and the unit gives the whole run 600 s.
RETRY = {429, 500, 502, 503, 504}


def read_ini(path: str) -> configparser.RawConfigParser:
    # feed2exec reads its config with RawConfigParser too: same keys, same values
    parser = configparser.RawConfigParser()
    parser.read(path)
    return parser


def url_of(parser: configparser.RawConfigParser, section: str) -> str:
    return parser.get(section, "url", fallback="").strip()


def seen_feeds(db: str) -> dict[str, str | None]:
    """Each seen section's recorded url; None when it was seen before urls were recorded."""
    if not Path(db).is_file():
        return {}
    seen: dict[str, str | None] = {}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        for table in ("feedcache", SEEDED):
            try:
                rows = con.execute(f"SELECT DISTINCT name FROM {table}").fetchall()
            except sqlite3.OperationalError:
                # no such table yet: nothing recorded there
                continue
            seen.update((r[0], None) for r in rows)
        try:
            urls = con.execute(f"SELECT name, url FROM {URLS}").fetchall()
        except sqlite3.OperationalError:
            urls = []  # a database from before urls were recorded
        seen.update((n, u) for n, u in urls if n in seen)
    finally:
        con.close()
    return seen


def record_urls(con: sqlite3.Connection, rows: list[tuple[str, str]]) -> None:
    # The urls get their own table and scout_seeded keeps its one column, so
    # the code from before urls were recorded still reads and writes a database
    # this one has written: a revert needs no change to the lens databases.
    con.execute(
        f"CREATE TABLE IF NOT EXISTS {URLS} (name text PRIMARY KEY, url text NOT NULL)"
    )
    con.executemany(f"INSERT OR REPLACE INTO {URLS} VALUES (?, ?)", rows)


def seeded(seed_ini: str, ini: str, db: str) -> None:
    lens = read_ini(ini)
    rows = [(s, url_of(lens, s)) for s in read_ini(seed_ini).sections()]
    con = sqlite3.connect(db)
    try:
        con.execute(f"CREATE TABLE IF NOT EXISTS {SEEDED} (name text PRIMARY KEY)")
        con.executemany(
            f"INSERT OR IGNORE INTO {SEEDED} VALUES (?)", [(s,) for s, _ in rows]
        )
        record_urls(con, rows)
        con.commit()
    finally:
        con.close()


def is_seen(
    seen: dict[str, str | None], parser: configparser.RawConfigParser, section: str
) -> bool:
    return section in seen and seen[section] in (None, url_of(parser, section))


def select(ini: str, db: str, seen_ones: bool) -> configparser.RawConfigParser:
    parser = read_ini(ini)
    seen = seen_feeds(db)
    for section in parser.sections():
        if is_seen(seen, parser, section) != seen_ones:
            parser.remove_section(section)
    return parser


def adopt(ini: str, db: str) -> None:
    """Record the current url of each section seen before urls were recorded.

    Such a database cannot tell whether a url changed since; its sections are
    taken as seen at the url they have now, so the first run after the upgrade
    does not catch every feed up again and drop the items new since the last run.
    """
    parser = read_ini(ini)
    seen = seen_feeds(db)
    rows = [
        (s, url_of(parser, s))
        for s in parser.sections()
        if s in seen and seen[s] is None
    ]
    if not rows:
        return
    con = sqlite3.connect(db)
    try:
        record_urls(con, rows)
        con.commit()
    finally:
        con.close()


def dump(parser: configparser.RawConfigParser) -> str:
    if not parser.sections():
        return ""
    out = io.StringIO()
    parser.write(out)
    return out.getvalue()


def fetch(req: urllib.request.Request) -> bytes:
    # urlopen returns only a 2xx answer (redirects followed); any other is an error
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def download(url: str, waits: list[float]) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "feed2exec"})
    for wait in waits:
        try:
            return fetch(req)
        except urllib.error.HTTPError as e:
            if e.code not in RETRY:
                raise
            e.close()
        time.sleep(wait)
    return fetch(req)


def retry_waits() -> list[float]:
    return [float(w) for w in os.environ.get("SCOUT_SEED_RETRY_WAITS", "10 60").split()]


def seed(ini: str, db: str, workdir: str) -> str:
    import feedparser

    adopt(ini, db)
    parser = select(ini, db, seen_ones=False)
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    waits = retry_waits()
    failed: list[str] = []
    for n, section in enumerate(parser.sections()):
        try:
            body = download(parser.get(section, "url", fallback="").strip(), waits)
        except (OSError, ValueError, http.client.HTTPException) as e:
            retried = isinstance(e, urllib.error.HTTPError) and e.code in RETRY
            failed.append(
                f"{section} ({e}{f', {len(waits) + 1} tries' if retried else ''})"
            )
            parser.remove_section(section)
            continue
        if not feedparser.parse(body).get("version"):
            failed.append(f"{section} (not a feed)")
            parser.remove_section(section)
            continue
        copy = work / f"{n}.feed"
        copy.write_bytes(body)
        parser.set(section, "url", copy.resolve().as_uri())
    (work / "failed").write_text("; ".join(failed))
    return dump(parser)


def config(ini: str, db: str) -> str:
    parser = select(ini, db, seen_ones=True)
    if parser.defaults().get("output", "").strip() == ECHO:
        parser.defaults()["output"] = PLUGIN
    for section in parser.sections():
        if parser.get(section, "output", fallback="").strip() == ECHO:
            parser.set(section, "output", PLUGIN)
    return dump(parser)


def allocate(sizes: dict[str, int], budget: int) -> dict[str, int]:
    """Fair shares of `budget`: small feeds whole, the rest split evenly."""
    alloc = dict.fromkeys(sizes, 0)
    pending = sorted(sizes, key=lambda g: sizes[g])
    remaining = max(budget, 0)
    while pending and sizes[pending[0]] <= remaining // len(pending):
        g = pending.pop(0)
        alloc[g] = sizes[g]
        remaining -= sizes[g]
    if pending:
        share, extra = divmod(remaining, len(pending))
        for g in [g for g in sizes if g in pending]:  # config order gets the remainder
            alloc[g] = share + (1 if extra > 0 else 0)
            extra -= 1
    return alloc


def tag(line: str) -> str:
    return line.split(" ", 1)[0]


def order(lens: str, budget: int, overflow: str) -> None:
    groups: dict[str, list[tuple[int, int, str]]] = {}
    for n, raw in enumerate(sys.stdin.read().splitlines()):
        if not raw.strip():
            continue
        parts = raw.split("\t", 2)
        if len(parts) == 3 and parts[1].lstrip("-").isdigit():
            feed, stamp, line = parts[0], int(parts[1]), parts[2]
        else:  # not a scout_echo line: keep it, undated
            feed, stamp, line = tag(raw), 0, raw
        groups.setdefault(feed or tag(line), []).append((stamp, n, line))
    for items in groups.values():
        items.sort(key=lambda it: (-it[0], it[1]))
    alloc = allocate({g: len(v) for g, v in groups.items()}, budget)
    kept: list[str] = []
    over: list[str] = []
    for g, items in groups.items():
        for i, (_, _, line) in enumerate(items):
            (kept if i < alloc[g] else over).append(f"{lens}\t{line}")
    if kept:
        sys.stdout.write("\n".join(kept) + "\n")
    if over:
        with open(overflow, "a") as f:
            f.write("\n".join(over) + "\n")


def day(text: str) -> date:
    return date.fromisoformat(text)


def history(cand_dir: str, lens: str, feeds: list[str]) -> dict[str, str]:
    """Each feed's latest candidates day with a line tagged by it."""
    files = sorted(Path(cand_dir).glob("????-??-??.txt"))
    last: dict[str, str] = {}
    for f in files:
        for line in f.read_text(errors="replace").splitlines():
            parts = line.split("\t", 1)
            if len(parts) == 2 and parts[0] == lens:
                last[tag(parts[1])] = f.stem
    return {name: last[name] for name in feeds if name in last}


def read_state(path: str) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    p = Path(path)
    if p.is_file():
        for line in p.read_text().splitlines():
            # url is the last column: the code from before urls were kept reads
            # the first four, so a revert needs no change to the state files
            cols = (line.split("\t") + ["", "", "", ""])[:5]
            if cols[0]:
                rows[cols[0]] = cols[1:]
    return rows


def write_state(path: str, rows: dict[str, list[str]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("".join("\t".join([n, *r]) + "\n" for n, r in rows.items()))
    tmp.replace(p)


def quiet(
    ini: str, state: str, today: str, days: int, cand_dir: str, legacy: bool
) -> str:
    parser = read_ini(ini)
    feeds = parser.sections()
    produced = {
        ln.split("\t", 1)[0] for ln in sys.stdin.read().splitlines() if ln.strip()
    }
    old = read_state(state)
    last = history(cand_dir, Path(state).stem, feeds) if legacy and not old else {}
    rows: dict[str, list[str]] = {}
    out: list[str] = []
    for name in feeds:
        url = url_of(parser, name)
        added, last_new, reported, was = old.get(
            name, [last.get(name, today), last.get(name, ""), "", url]
        )
        if was and was != url:
            added, last_new, reported = today, "", ""
        if name in produced:
            last_new, reported = today, ""
        rows[name] = [added, last_new, reported, url]
        since = max(added, last_new)
        if not reported and (day(today) - day(since)).days >= days:
            out.append(f"{name}\t{last_new or 'none since ' + added}")
    write_state(state, rows)
    return "".join(f"{ln}\n" for ln in out)


def quiet_sent(state: str, feed: str, today: str) -> None:
    rows = read_state(state)
    if feed in rows:
        rows[feed][2] = today
        write_state(state, rows)


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "seed":
        sys.stdout.write(seed(argv[1], argv[2], argv[3]))
        return 0
    if len(argv) == 3 and argv[0] == "config":
        sys.stdout.write(config(argv[1], argv[2]))
        return 0
    if len(argv) == 4 and argv[0] == "seeded":
        seeded(argv[1], argv[2], argv[3])
        return 0
    if len(argv) == 4 and argv[0] == "order" and argv[2].isdigit():
        order(argv[1], int(argv[2]), argv[3])
        return 0
    if len(argv) == 7 and argv[0] == "quiet" and argv[4].isdigit():
        sys.stdout.write(
            quiet(argv[1], argv[2], argv[3], int(argv[4]), argv[5], argv[6] == "1")
        )
        return 0
    if len(argv) == 4 and argv[0] == "quiet-sent":
        quiet_sent(argv[1], argv[2], argv[3])
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
