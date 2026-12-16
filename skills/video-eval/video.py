#!/usr/bin/env python3
"""File an item its producer has judged against the intake rubric (rubric.md
beside this file): check the report, keep it and append one index row. Video
intake is retired: a video link or a video file is answered so, and nothing is
queued, fetched or transcribed.

    video.py <link or media file>             a video: answers that intake is retired
    video.py door <message text>              Kit's drop door: a bare video link
    video.py door-file <saved video>          Kit's drop door: a video file
    video.py idea [file]                      file a judged idea's report (scout)
    video.py link [file] --origin O [--check] file a judged link's or article's report
    video.py note [file] --origin O [--check] file a judged text note's report
    video.py repo [file] --origin O [--check] file a judged repo's or tool's report
    video.py index                            the index of every item judged

The door subcommands are run by the video-drop-door gateway plugin before
Kit's model sees a Telegram message (docs/runbook.md, "Video drop door"):
exit 0 prints the retired reply, exit 2 means the message is not for the door
and goes to the model unchanged.

Origin is who sent the item: kit (the owner on Telegram), firstmate (the owner
in chat, filed on the host) or scout (the ideas scout). It is recorded with the
item; the judge never takes it into account.

Before a fresh row the index is searched for the same item (its normalized URL,
or its title): a repeat answers with the earlier verdict, date and reason, and
is not judged again under the same rubric version; after a rubric change,
sending it again judges it again.

Everything is kept on this host in a private directory (INTAKE_DIR, default
~/.life-state/intake, mode 0700): reports/ and index.md for good (index.md is
appended to by this script; the two trailing status/ref cells a row may
carry were written in place under the same lock by the retired intake shape step). What is left in
transcripts/ and inbox/ from before video intake was retired is deleted after
VIDEO_RETENTION_DAYS (default 14) days, at the next filing.

`idea` files an idea the ideas scout proposes, already judged against the
rubric by its producer. Its report carries the idea's claim and the link of its
primary source, the source it is recorded and matched under.

`link` files a link or an article that is not a video the same way, from any
origin: its producer has read it and judged it against the same rubric. Its
report carries the item's own link, the source it is recorded and matched
under (a YouTube or Instagram video is refused). It is judged in the standard
mode, or claim-check with --check.

A note is the owner's own text or voice note, judged as kind note. `note`
files one its producer has judged, the same way as a link: its report carries
the note's text, and it is recorded and matched under that text's digest
(note:<digest>). Its report is kept in reports/notes/.

`repo` files a repo or a tool the same way as a link: its producer has read
the repo or the tool's page and judged it, and its report carries the item's
own link (the repo, else the tool's homepage), the source it is recorded and
matched under, so a repo sent once as a link answers with that verdict. Its
report is kept in reports/repos/.

Envelope and receipt (docs/runbook.md, "Envelope and receipt"): `idea`, `link`,
`note` and `repo` take the envelope as `--owner W --class C --acceptance A
[--fingerprint F] [--thread T]` (the origin is `--origin`, always scout for
`idea`). With any of them given, a door refuses an item missing a field (exit 2)
and prints the receipt `{id, url, state}` as one JSON line after its usual
answer; the fields are kept beside the item's report. Without them nothing
changes. Nothing here queues a job: the envelope is checked and kept beside the
report, and the receipt is its record.

Exit 1 is an unexpected failure (reason on stderr), 2 a usage error, 3 a
report that does not follow the rubric.

Env: INTAKE_DIR            private directory
     VIDEO_RETENTION_DAYS  days a leftover transcript or waiting file is kept
                           (default 14)
"""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse

INSTAGRAM_HOSTS = {"instagram.com", "instagr.am"}
YOUTUBE_HOSTS = {"youtube.com", "music.youtube.com", "youtube-nocookie.com"}
# Instagram's shortcode alphabet; "audio" is the /reels/audio/<id> page, not a reel.
SHORTCODE = re.compile(r"[A-Za-z0-9_-]{6,}")
NOT_A_CODE = {"audio"}
POST_KINDS = {"reel", "reels", "p", "tv"}
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")

RETIRED = "video intake is retired: nothing was queued, and no verdict will follow"
IDEA = "idea"
IDEA_FIELDS = ("claim", "source")
IDEA_MODE = "claim-check"
IDEA_ORIGIN = "scout"
LINK = "link"
LINK_FIELDS = ("source",)
NOTE = "note"
NOTE_FIELDS = ("note",)
NOTE_LIMIT = 4096
REPO = "repo"
REPO_FIELDS = ("source",)
ORIGINS = ("kit", "firstmate", "scout")
# The envelope flags beyond --origin; any of them given means an envelope.
ENVELOPE_FLAGS = ("owner", "class", "acceptance", "fingerprint", "thread")
USAGE = (
    "usage: video.py <link or media file> | door <message text> | door-file <saved video>\n"
    "       video.py idea [file] < report\n"
    "       video.py link [file] --origin kit|firstmate|scout [--check] < report\n"
    "       video.py note [file] --origin kit|firstmate|scout [--check] < report\n"
    "       video.py repo [file] --origin kit|firstmate|scout [--check] < report\n"
    "       video.py index\n"
    "  envelope (idea, link, note, repo; prints a receipt):\n"
    "       --owner W --class dev|ops|finance|life|unclear --acceptance A\n"
    "       [--fingerprint F] [--thread T]"
)

DEFAULT_RETENTION_DAYS = 14
CELL_LIMIT = 160
HEAD_LIMIT = 200
WORK_PREFIX = "work-"
CUT = "[cut to fit the rubric's one-screen cap]"
MEDIA_SUFFIXES = {".mp4", ".m4a", ".mp3", ".mov", ".webm", ".mkv", ".ogg", ".wav"}

INDEX_COLUMNS = (
    "date",
    "kind",
    "origin",
    "category",
    "source",
    "title",
    "gist",
    "verdict",
    "reason",
    "project",
    "recheck",
    "next step or why",
    "rubric",
    "report",
)
# Trailing cells of rows the retired intake shape step marked: `shaping <item>` /
# `handed-off <issue url>`; still read, never written.
SHAPE_MARKS = ("status", "ref")
INDEX_HEAD = (
    "# Intake index\n\n"
    "Every item judged, one row each, appended by skills/video-eval/video.py and\n"
    'never edited by hand (docs/runbook.md, "Video evaluation"). Verdicts and\n'
    "codes are the rubric's (skills/video-eval/rubric.md, its version in `rubric`).\n\n"
    "| " + " | ".join(INDEX_COLUMNS) + " |\n"
    "|" + " --- |" * len(INDEX_COLUMNS) + "\n"
)


@dataclass(frozen=True)
class Item:
    """The video a link names. ident is the reel's shortcode or the video's
    id; share marks an Instagram share link."""

    source: str
    ident: str
    share: bool = False

    @property
    def url(self) -> str:
        if self.source == "instagram":
            kind = "share/reel" if self.share else "reel"
            return f"https://www.instagram.com/{kind}/{self.ident}/"
        return f"https://www.youtube.com/watch?v={self.ident}"


def _host(u) -> str:
    return (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")


def _first_url(arg: str):
    words = arg.strip().split()
    if not words:
        return None
    u = urlparse(words[0] if "//" in words[0] else "https://" + words[0])
    return u if u.scheme in ("http", "https") else None


def parse_reel(arg: str) -> Item | None:
    """The reel a link points at, or None when it is not an Instagram video
    post. Query strings, fragments and the account name are dropped. The link
    may be the first word of a longer message."""
    u = _first_url(arg)
    if u is None or _host(u) not in INSTAGRAM_HOSTS:
        return None
    parts = [p for p in u.path.split("/") if p]
    share = parts[:1] == ["share"]
    if share:
        parts = parts[1:]
    elif len(parts) > 2 and parts[1] in POST_KINDS:
        parts = parts[1:]  # /<account>/reel/<code>
    # Share links read /share/reel/<token> or /share/<token>.
    if share and len(parts) == 1:
        parts = ["reel", parts[0]]
    if len(parts) < 2 or parts[0] not in POST_KINDS:
        return None
    code = parts[1]
    if code in NOT_A_CODE or not SHORTCODE.fullmatch(code) or len(code) > 60:
        return None
    return Item("instagram", code, share)


def parse_youtube(arg: str) -> Item | None:
    """The video a YouTube link points at (watch, youtu.be, shorts, live,
    embed), or None. Only the id is kept."""
    u = _first_url(arg)
    if u is None:
        return None
    host, parts = _host(u), [p for p in u.path.split("/") if p]
    cand = ""
    if host == "youtu.be" and parts:
        cand = parts[0]
    elif host in YOUTUBE_HOSTS:
        if parts[:1] == ["watch"]:
            cand = parse_qs(u.query).get("v", [""])[0]
        elif parts[:1] in (["shorts"], ["embed"], ["live"], ["v"]) and len(parts) > 1:
            cand = parts[1]
    return Item("youtube", cand) if VIDEO_ID.fullmatch(cand) else None


def parse_link(arg: str) -> Item | None:
    return parse_reel(arg) or parse_youtube(arg)


TRACKING = re.compile(r"utm_.*|fbclid|gclid|igsh|igshid|si|feature|ref|ref_src")


def normalize_url(url: str) -> str:
    """The form an item is recorded and matched under: a reel or a YouTube
    video by its id alone, any other link without scheme case, www., tracking
    parameters, fragment or trailing slash."""
    item = parse_link(url)
    if item is not None:
        return item.url
    if url.startswith(("file:", "note:")):
        return url
    u = urlparse(url.strip() if "//" in url else "https://" + url.strip())
    query = urlencode(
        [(k, v) for k, v in parse_qsl(u.query) if not TRACKING.fullmatch(k.lower())]
    )
    path = u.path.rstrip("/")
    return f"https://{_host(u)}{path}" + (f"?{query}" if query else "")


def normalize_title(title: str) -> str:
    """A title as matched across sources: case, punctuation and spacing
    dropped. Too short or generic a title ("Video by <account>") matches
    nothing, so two different reels are never taken for one."""
    t = " ".join(re.sub(r"[\W_]+", " ", title.casefold()).split())
    if len(t) < 12 or t.startswith("video by ") or t in ("unknown", "untitled"):
        return ""
    return t


# --- the private directory ------------------------------------------------------


def private_root() -> Path:
    root = Path(os.environ.get("INTAKE_DIR") or Path.home() / ".life-state" / "intake")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.chmod(0o700)
    (root / "reports").mkdir(mode=0o700, exist_ok=True)
    return root


def prune(root: Path, days: int, now: float | None = None) -> None:
    """Retention for what video intake left behind: transcripts and waiting
    files older than `days`, and the work directory of a run that died before it
    could clean up. Reports and the index are kept."""
    now = time.time() if now is None else now
    for entry in root.iterdir():
        stale = now - entry.stat().st_mtime > 86400
        if entry.is_dir() and entry.name.startswith(WORK_PREFIX) and stale:
            shutil.rmtree(entry, ignore_errors=True)
    for sub in ("transcripts", "inbox"):
        if not (root / sub).is_dir():
            continue
        for f in (root / sub).iterdir():
            if f.is_file() and now - f.stat().st_mtime > days * 86400:
                f.unlink(missing_ok=True)


def _private_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


# --- the rubric -------------------------------------------------------------------


@dataclass(frozen=True)
class Rubric:
    path: Path
    version: int
    lists: dict

    def list(self, name: str) -> list[str]:
        return self.lists[name]

    @property
    def stamp(self) -> str:
        return f"v{self.version}"


def rubric_path() -> Path:
    return Path(
        os.environ.get("VIDEO_RUBRIC") or Path(__file__).resolve().parent / "rubric.md"
    )


def load_rubric(path: Path | None = None) -> Rubric:
    """The machine-read block at the top of rubric.md: its version, closed
    lists and length cap."""
    path = path or rubric_path()
    text = path.read_text()
    m = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    if not m:
        raise ValueError(f"{path}: no front matter")
    meta = {}
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        meta[k.strip()] = v.strip()
    lists = {
        k: [x.strip() for x in v.split(",") if x.strip()]
        for k, v in meta.items()
        if k not in ("rubric", "version", "max-lines", "max-chars")
    }
    lists["max-lines"] = int(meta["max-lines"])
    lists["max-chars"] = int(meta["max-chars"])
    return Rubric(path, int(meta["version"]), lists)


# --- the drop door ------------------------------------------------------------------
#
# Kit's Telegram chat has a door in front of the model (the video-drop-door
# plugin, compose/openclaw-gateway/plugins/video-drop-door): a message that is
# one bare video link, or that carries a video file, is answered here with the
# retired reply, no model turn.

DOOR_MAX = 2048


def door_link(text: str) -> Item | None:
    """The video a message names when its whole text, trimmed, is one YouTube
    or Instagram link; None for anything else, a link inside prose included.
    Strict on shape: printable ASCII with no spaces, an explicit http(s)
    scheme, no user or password, no port but the default."""
    t = text.strip()
    if not t or len(t) > DOOR_MAX or not (t.isascii() and t.isprintable()):
        return None
    if " " in t:
        return None
    try:
        u = urlparse(t)
        port = u.port
    except ValueError:
        return None
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        return None
    if u.username is not None or u.password is not None or port not in (None, 80, 443):
        return None
    return parse_link(t)


def door(text: str) -> str | None:
    """The door for a message's text: the retired reply for a video link, or
    None to leave it to the model."""
    return None if door_link(text) is None else RETIRED


def _media_file(media: Path) -> bool:
    """A regular file, not a link, with a media suffix. Never read."""
    try:
        st = media.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(st.st_mode) and media.suffix.lower() in MEDIA_SUFFIXES


def door_file(media: Path) -> str | None:
    """The door for a file the gateway saved: the retired reply for a video
    file, else None."""
    return RETIRED if _media_file(media) else None


# --- the report ---------------------------------------------------------------------


@dataclass
class Report:
    head: dict
    sections: list[tuple[str, list[str]]]
    verdict: dict


TEST_LINE = re.compile(r"([a-z-]+)\s+(pass|fail)", re.IGNORECASE)


def parse_report(
    text: str, rubric: Rubric, today: datetime.date, fields: tuple[str, ...] = ()
) -> tuple[Report | None, list[str]]:
    """The judge's report against the rubric: (report, []) or (None, reasons).
    fields are header lines the item's kind needs besides the three."""
    lines = [
        ln.rstrip() for ln in text.strip().splitlines() if not ln.startswith("```")
    ]
    errors: list[str] = []
    head: dict = {}
    sections: list[tuple[str, list[str]]] = []
    for ln in lines:
        if ln.startswith("## "):
            sections.append((ln[3:].strip(), []))
        elif sections:
            if ln.strip() or sections[-1][1]:
                sections[-1][1].append(ln)
        elif ": " in ln:
            k, v = ln.split(": ", 1)
            k, v = k.strip().lower(), v.strip()
            head[k] = v if k in ("source", "note") else v[:HEAD_LIMIT]
    for k in ("title", "category", "gist", *fields):
        if not head.get(k):
            errors.append(f"the header has no {k.capitalize()}: line")
    if head.get("category") and head["category"] not in rubric.list("categories"):
        errors.append(
            f"Category {head['category']!r} is not one of: {', '.join(rubric.list('categories'))}"
        )
    want = rubric.list("sections")
    got = [name for name, _ in sections]
    if [g.lower() for g in got] != [w.lower() for w in want]:
        errors.append(
            f"the sections must be exactly, in order: {'; '.join(want)} (got: {'; '.join(got) or 'none'})"
        )
    sections = [
        (want[i] if i < len(want) else n, body) for i, (n, body) in enumerate(sections)
    ]
    for name, body in sections:
        while body and not body[-1].strip():
            body.pop()
        if not body:
            errors.append(f"section {name!r} is empty")
    verdict: dict = {}
    body = dict(sections).get("Verdict")
    if body is not None:
        verdict, why = _verdict(body, rubric, today)
        errors += why
    conf = dict(sections).get("Confidence")
    if conf:
        word = conf[0].split()[0].strip(".,:-").lower() if conf[0].split() else ""
        if word not in rubric.list("confidence"):
            errors.append(
                f"Confidence must start with one of: {', '.join(rubric.list('confidence'))}"
            )
    if errors:
        return None, errors
    sections = [
        (n, _verdict_lines(verdict) if n == "Verdict" else b) for n, b in sections
    ]
    return Report(head, sections, verdict), []


def _verdict(
    body: list[str], rubric: Rubric, today: datetime.date
) -> tuple[dict, list[str]]:
    f = {}
    for ln in body:
        k, sep, v = ln.partition(":")
        if sep:
            f[k.strip().lower()] = v.strip()
    errors = []
    tests = {t.lower(): r.lower() for t, r in TEST_LINE.findall(f.get("tests", ""))}
    want = rubric.list("tests")
    if sorted(tests) != sorted(want):
        errors.append(f"Tests: must give pass or fail for each of: {', '.join(want)}")
    v = f.get("verdict", "").lower()
    out = {"tests": tests, "verdict": v, "next": f.get("next step", "")}
    if v not in rubric.list("verdicts"):
        errors.append(f"Verdict: must be one of: {', '.join(rubric.list('verdicts'))}")
    if v in ("accept", "adopt") and any(r != "pass" for r in tests.values()):
        errors.append(f"{v} needs every test passed; a failed test is a park or a drop")
    if v == "accept":
        out["project"] = f.get("project", "")
        if not out["project"]:
            errors.append("accept needs a Project: line naming what it feeds")
    elif v == "park":
        out["recheck"] = f.get("recheck", "")
        try:
            due = datetime.date.fromisoformat(out["recheck"])
        except ValueError:
            due = None
        if due is None or due <= today:
            errors.append("park needs a Recheck: YYYY-MM-DD date after today")
    elif v == "drop":
        code, _, why = f.get("reason", "").partition(" - ")
        out["reason"], out["why"] = code.strip(), why.strip()
        if out["reason"] not in rubric.list("drop-reasons"):
            errors.append(
                f"drop needs Reason: <code> - <one sentence>, the code one of: {', '.join(rubric.list('drop-reasons'))}"
            )
        elif not out["why"]:
            errors.append("drop needs one sentence after its reason code")
        out["next"] = out["next"] or "none"
    if not out["next"]:
        errors.append("the Verdict section needs a Next step: line")
    return out, errors


def _verdict_lines(v: dict) -> list[str]:
    tests = ", ".join(f"{t} {r}" for t, r in v["tests"].items())
    lines = [f"Tests: {tests}", f"Verdict: {v['verdict']}"]
    if v["verdict"] == "accept":
        lines.append(f"Project: {v['project']}")
    elif v["verdict"] == "park":
        lines.append(f"Recheck: {v['recheck']}")
    elif v["verdict"] == "drop":
        lines.append(f"Reason: {v['reason']} - {v['why']}")
    return lines + [f"Next step: {v['next']}"]


def _render_body(r: Report) -> str:
    out = [
        f"Title: {r.head['title']}",
        f"Category: {r.head['category']}",
        f"Gist: {r.head['gist']}",
    ]
    for name, body in r.sections:
        out += ["", f"## {name}", *body]
    return "\n".join(out)


def fit(r: Report, max_lines: int, max_chars: int) -> bool:
    """Cut the report to the rubric's cap, from the end of the longest section
    first (never the Verdict), each cut section ending in the marker. Returns
    whether anything was cut."""
    cut = set()

    def size() -> tuple[int, int]:
        text = _render_body(r)
        return len(text.splitlines()), len(text)

    for i, (name, body) in enumerate(r.sections):
        long = [ln if len(ln) <= 400 else ln[:397] + "..." for ln in body]
        if long != body:
            r.sections[i] = (name, long)
            cut.add(name)
    while True:
        lines, chars = size()
        if lines <= max_lines and chars <= max_chars:
            break
        cands = [
            (sum(len(x) for x in b), i)
            for i, (n, b) in enumerate(r.sections)
            if n != "Verdict" and len([x for x in b if x != CUT]) > 1
        ]
        if not cands:
            break
        _, i = max(cands)
        name, body = r.sections[i]
        body = [x for x in body if x != CUT][:-1] + [CUT]
        r.sections[i] = (name, body)
        cut.add(name)
    return bool(cut)


def stamp(
    r: Report,
    item_url: str,
    origin: str,
    mode: str,
    rubric: Rubric,
    now: float,
    kind: str,
) -> str:
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    body = _render_body(r).split("\n", 3)
    field = {IDEA: "claim", NOTE: "note"}.get(kind, "")
    extra = [f"{field.capitalize()}: {r.head[field]}"] if r.head.get(field) else []
    return (
        "\n".join(
            [
                body[0],
                f"Kind: {kind} | Category: {r.head['category']} | Origin: {origin}",
                f"Source: {item_url}",
                f"Evaluated: {day} | Rubric: video-eval {rubric.stamp} ({mode})",
                body[2],
                *extra,
                body[3] if len(body) > 3 else "",
            ]
        ).rstrip()
        + "\n"
    )


def _row(
    r: Report,
    kind: str,
    origin: str,
    url: str,
    rubric: Rubric,
    root: Path,
    path: Path,
    now: float,
) -> dict:
    v = r.verdict
    return {
        "date": time.strftime("%Y-%m-%d", time.gmtime(now)),
        "kind": kind,
        "origin": origin,
        "category": r.head["category"],
        "source": url,
        "title": r.head["title"],
        "gist": r.head["gist"],
        "verdict": v["verdict"],
        "reason": v.get("reason", ""),
        "project": v.get("project", ""),
        "recheck": v.get("recheck", ""),
        "next step or why": v.get("why") or v["next"],
        "rubric": rubric.stamp,
        "report": str(path.relative_to(root)),
    }


def file_idea(
    text: str, now: float | None = None, fields: dict | None = None
) -> tuple[int, str]:
    """(exit code, output) for `idea`, always filed as the scout's. The idea is
    recorded under its primary source's link."""
    return _file_direct(text, IDEA, IDEA_FIELDS, IDEA_ORIGIN, IDEA_MODE, now, fields)


def file_link(
    text: str,
    origin: str,
    check: bool = False,
    now: float | None = None,
    fields: dict | None = None,
) -> tuple[int, str]:
    """(exit code, output) for `link`: a link or an article, recorded under its
    own link."""
    mode = _producer_mode(origin, check)
    return _file_direct(text, LINK, LINK_FIELDS, origin, mode, now, fields)


def file_note(
    text: str,
    origin: str,
    check: bool = False,
    now: float | None = None,
    fields: dict | None = None,
) -> tuple[int, str]:
    """(exit code, output) for `note`: a text note, recorded under its text's
    digest."""
    mode = _producer_mode(origin, check)
    return _file_direct(text, NOTE, NOTE_FIELDS, origin, mode, now, fields)


def file_repo(
    text: str,
    origin: str,
    check: bool = False,
    now: float | None = None,
    fields: dict | None = None,
) -> tuple[int, str]:
    """(exit code, output) for `repo`: a repo or a tool, recorded under its
    own link."""
    mode = _producer_mode(origin, check)
    return _file_direct(text, REPO, REPO_FIELDS, origin, mode, now, fields)


def _producer_mode(origin: str, check: bool) -> str:
    if origin not in ORIGINS:
        raise ValueError(f"unknown origin {origin!r}: one of {', '.join(ORIGINS)}")
    return "claim-check" if check else "standard"


def _file_direct(
    text: str,
    kind: str,
    fields: tuple[str, ...],
    origin: str,
    mode: str,
    now: float | None = None,
    envelope_fields: dict | None = None,
) -> tuple[int, str]:
    """(exit code, output) for an item its producer has judged already: the
    three lines, an earlier verdict for the same item, or the reasons the
    report does not follow the rubric. Its report is kept in reports/<kind>s/,
    apart from the video reports. With envelope fields the output ends with the receipt line, and
    the envelope is kept beside the report (see `_keep_envelope`)."""
    now = time.time() if now is None else now
    rubric = load_rubric()
    if kind not in rubric.list("kinds"):
        raise ValueError(f"{rubric.path} has no {kind} kind")
    today = datetime.date(*time.gmtime(now)[:3])
    r, errors = parse_report(text, rubric, today, fields)
    url = ""
    if r is not None and kind == NOTE:
        note = " ".join(r.head["note"].split())
        if len(note) > NOTE_LIMIT:
            r, errors = None, [f"Note: must be at most {NOTE_LIMIT} characters"]
        else:
            digest = hashlib.sha256(note.casefold().encode()).hexdigest()[:16]
            url = f"note:{digest}"
    elif r is not None:
        u = urlparse(r.head["source"])
        if u.scheme not in ("http", "https") or not u.netloc:
            what = "the primary source" if kind == IDEA else "the item"
            r, errors = None, [f"Source: must be the http(s) link of {what}"]
        elif kind in (LINK, REPO) and parse_link(r.head["source"]) is not None:
            why = "Source: is a YouTube or Instagram video: video intake is retired"
            r, errors = None, [why]
        else:
            url = normalize_url(r.head["source"])
            if _cell(url) != url:
                why = f"Source: must fit an index cell: at most {CELL_LIMIT} characters, no |"
                r, errors = None, [why]
    if r is None:
        return 3, "report rejected - fix it and file it again:\n" + "\n".join(
            f"- {e}" for e in errors
        )
    root = private_root()
    prune(root, int(os.environ.get("VIDEO_RETENTION_DAYS", DEFAULT_RETENTION_DAYS)))
    row = earlier(root, url, "" if kind == NOTE else r.head["title"], rubric.stamp)
    if row is not None:
        if normalize_url(row["source"]) != url:
            _append_repeat(root, row, url, origin, rubric, kind)
        out = "\n".join(repeat_reply(row))
        return 0, out + _direct_receipt(
            root, row, origin, url, envelope_fields, now, True
        )
    fit(r, rubric.list("max-lines"), rubric.list("max-chars"))
    key = hashlib.sha256(url.encode()).hexdigest()[:16]
    path = root / "reports" / f"{kind}s" / f"{kind}-{key}.{rubric.stamp}.md"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _private_write(path, stamp(r, url, origin, mode, rubric, now, kind))
    row = _row(r, kind, origin, url, rubric, root, path, now)
    append_row(root, row)
    out = "\n".join(reply_lines(row, root))
    return 0, out + _direct_receipt(root, row, origin, url, envelope_fields, now, False)


def _report_id(row: dict) -> str:
    """The id of a directly filed item: its report's name without the rubric
    stamp and suffix (idea-<key>)."""
    return Path(row["report"]).name.split(".")[0]


def _direct_receipt(
    root: Path,
    row: dict,
    origin: str,
    url: str,
    fields: dict | None,
    now: float,
    repeat: bool,
) -> str:
    """The receipt line (with its newline) for an item filed directly, or
    nothing when no envelope was given: the id of the report, its path as the
    url, and the state completed (it was judged when it was filed)."""
    if not fields:
        return ""
    jid = _report_id(row)
    env = envelope(
        {**fields, "origin": origin}, default_fingerprint=url, default_thread=jid
    )
    _keep_envelope(root / row["report"], env, now, repeat)
    r = {"id": jid, "url": str(root / row["report"]), "state": "completed"}
    return "\n" + json.dumps(r, separators=(",", ":"))


def _keep_envelope(report: Path, env: dict, now: float, repeat: bool) -> None:
    """The envelope beside the report it came with (<report>.envelope.json).
    An item filed again keeps its first envelope and gains a count and the
    latest occurrence."""
    path = report.with_name(report.name + ".envelope.json")
    kept = {}
    if repeat and path.is_file():
        try:
            kept = json.loads(path.read_text())
        except ValueError:
            kept = {}
    kept.setdefault("envelope", env)
    kept["count"] = kept.get("count", 0) + 1
    kept["latest"] = {
        "at": now,
        **{k: env[k] for k in ("origin", "thread") if env.get(k)},
    }
    _private_write(path, json.dumps(kept, indent=1, sort_keys=True) + "\n")


# --- the index ----------------------------------------------------------------------


def _cell(value: str) -> str:
    v = " ".join(str(value).replace("|", "/").split())
    return v if len(v) <= CELL_LIMIT else v[: CELL_LIMIT - 3] + "..."


def read_index(root: Path) -> list[dict]:
    try:
        text = (root / "index.md").read_text()
    except OSError:
        return []
    rows = []
    for ln in text.splitlines():
        if not ln.startswith("| ") or ln.startswith("| date |"):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        # A row the shape step handed on carries two trailing cells (status, ref).
        if len(cells) in (len(INDEX_COLUMNS), len(INDEX_COLUMNS) + 2) and set(
            cells
        ) != {"---"}:
            rows.append(dict(zip(INDEX_COLUMNS + SHAPE_MARKS, cells)))
    return rows


@contextlib.contextmanager
def _index_lock(root: Path):
    with open(root / ".index.lock", "a") as f:
        os.chmod(f.fileno(), 0o600)
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def append_row(root: Path, row: dict) -> bool:
    """Append one row, atomically, unless the index already has this source
    under this rubric version (a retried report). The file is only ever
    appended to; the header is written once, when it is created."""
    index = root / "index.md"
    with _index_lock(root):
        for old in read_index(root):
            if old["source"] == _cell(row["source"]) and old["rubric"] == row["rubric"]:
                return False
        line = "| " + " | ".join(_cell(row.get(c, "")) for c in INDEX_COLUMNS) + " |\n"
        fd = os.open(index, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            if os.fstat(fd).st_size == 0:
                line = INDEX_HEAD + line
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    return True


def earlier(root: Path, url: str, title: str, stamp: str) -> dict | None:
    """The first index row for the same item under this rubric version (stamp):
    its normalized URL, else its normalized title. Any producer's row counts:
    the index is shared. A note is matched by its source only: its title is the
    judge's own wording. A verdict holds only for the rubric it was judged
    under, so an item sent again after a rubric change is judged again."""
    url = normalize_url(url)
    title = normalize_title(_cell(title))
    for row in read_index(root):
        if row["rubric"] != stamp:
            continue
        if normalize_url(row["source"]) == url:
            return row
        if title and row["kind"] != NOTE and normalize_title(row["title"]) == title:
            return row
    return None


def _append_repeat(
    root: Path, row: dict, url: str, origin: str, rubric: Rubric, kind: str
) -> None:
    """The same item from another source: its own row, a duplicate of the
    earlier one, pointing at the earlier report."""
    append_row(
        root,
        {
            "date": time.strftime("%Y-%m-%d", time.gmtime()),
            "kind": kind,
            "origin": origin,
            "category": row["category"],
            "source": url,
            "title": row["title"],
            "gist": row["gist"],
            "verdict": "drop",
            "reason": "duplicate",
            "next step or why": f"same as {row['source']} ({row['date']}: {row['verdict']})",
            "rubric": rubric.stamp,
            "report": row["report"],
        },
    )


def _verdict_word(row: dict) -> str:
    v = row["verdict"]
    if row.get("reason"):
        return f"{v} ({row['reason']})"
    if v == "accept" and row.get("project"):
        return f"{v} -> {row['project']}"
    if v == "adopt":
        return "adopt - try it as it is"
    if v == "park" and row.get("recheck"):
        return f"{v} until {row['recheck']}"
    return v


def reply_lines(row: dict, root: Path) -> list[str]:
    """The origin's answer, three lines: title; kind, category, verdict and
    reason code with the next step or the reason; the report."""
    return [
        row["title"][:120],
        f"{row['kind']} · {row['category']} · {_verdict_word(row)}: {row['next step or why']}"[
            :300
        ],
        f"report: {root / row['report']}",
    ]


def repeat_reply(row: dict) -> list[str]:
    root = private_root()
    return [
        row["title"][:120],
        f"{row['kind']} · {row['category']} · already judged {row['date']}: "
        f"{_verdict_word(row)}: {row['next step or why']}"[:300],
        f"report: {root / row['report']}",
    ]


# --- the envelope ----------------------------------------------------------------------


ENVELOPE_CLASSES = ("dev", "ops", "finance", "life", "unclear")
ENVELOPE_REQUIRED = ("origin", "owner", "class", "acceptance")
ENVELOPE_FIELDS = (*ENVELOPE_REQUIRED, "fingerprint", "thread")


def envelope(
    fields: dict, *, default_fingerprint: str = "", default_thread: str = ""
) -> dict:
    """The envelope from the fields a door was given, or ValueError naming what
    a door refuses: a missing required field, a class or an unknown field
    outside the list. The fingerprint and the thread, when a door gives none,
    are the item's own."""
    unknown = sorted(set(fields) - set(ENVELOPE_FIELDS))
    if unknown:
        raise ValueError(f"unknown envelope field: {', '.join(unknown)}")
    env = {k: " ".join(str(fields.get(k) or "").split()) for k in ENVELOPE_FIELDS}
    env["fingerprint"] = env["fingerprint"] or default_fingerprint
    env["thread"] = env["thread"] or default_thread
    missing = [k for k in ENVELOPE_REQUIRED if not env[k]]
    if missing:
        raise ValueError(f"envelope missing: {', '.join(missing)}")
    if env["class"] not in ENVELOPE_CLASSES:
        raise ValueError(f"envelope class must be one of {', '.join(ENVELOPE_CLASSES)}")
    return env


# --- the command line ---------------------------------------------------------------


def _flags(args: list[str]) -> tuple[list[str], str, bool, dict]:
    """(arguments, origin, check, envelope fields): the envelope fields are
    only those the caller gave, empty when it gave none."""
    origin, check, rest, fields = "kit", False, [], {}
    it = iter(args)
    for a in it:
        if a == "--check":
            check = True
        elif a == "--origin":
            origin = next(it, "")
        elif a.startswith("--") and a[2:] in ENVELOPE_FLAGS:
            fields[a[2:]] = next(it, "")
        else:
            rest.append(a)
    return rest, origin, check, fields


def main(argv: list[str]) -> int:
    # The door's argument is the owner's message as sent, never read for flags.
    door_cmd = argv[1] if len(argv) == 3 and argv[1] in ("door", "door-file") else ""
    args, origin, check, fields = (
        ([], "kit", False, {}) if door_cmd else _flags(argv[1:])
    )
    if not door_cmd and (not args or args[0] in ("-h", "--help")):
        print(__doc__.split("\n\n")[0] + "\n" + USAGE, file=sys.stderr)
        return 2
    os.umask(0o077)
    cmd, rest = (door_cmd, argv[2:]) if door_cmd else (args[0], args[1:])
    try:
        if fields:
            # A door refuses an item missing a field, before it files anything.
            try:
                env_origin = IDEA_ORIGIN if cmd == "idea" else origin
                envelope(
                    {**fields, "origin": env_origin},
                    default_fingerprint="-",
                    default_thread="-",
                )
            except ValueError as e:
                print(f"video refused: {e}", file=sys.stderr)
                return 2
        if cmd in ("door", "door-file"):
            out = door(rest[0]) if cmd == "door" else door_file(Path(rest[0]))
            if out is None:
                print("not for the door", file=sys.stderr)
                return 2
            print(out)
            return 0
        if cmd == "idea" and len(rest) <= 1 and "--origin" not in argv:
            text = Path(rest[0]).read_text() if rest else sys.stdin.read()
            code, out = file_idea(text, fields=fields)
            print(out, file=sys.stderr if code else sys.stdout)
            return code
        if cmd in ("link", "note", "repo") and len(rest) <= 1:
            text = Path(rest[0]).read_text() if rest else sys.stdin.read()
            filer = {"link": file_link, "note": file_note, "repo": file_repo}[cmd]
            code, out = filer(text, origin, check, fields=fields)
            print(out, file=sys.stderr if code else sys.stdout)
            return code
        if cmd == "index" and not rest:
            index = private_root() / "index.md"
            print(
                index.read_text() if index.is_file() else "the index is empty", end=""
            )
            return 0
        if (
            cmd in ("idea", "link", "note", "repo", "index", "door", "door-file")
            or rest
        ):
            print(USAGE, file=sys.stderr)
            return 2
        if parse_link(cmd) is None and not _media_file(Path(cmd.strip()).expanduser()):
            print(
                f"not a YouTube or Instagram video link or a media file: {cmd}",
                file=sys.stderr,
            )
            return 2
        print(RETIRED)
        return 0
    except FileNotFoundError as e:  # the report file
        print(f"video failed: {e.filename} is not there", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"video failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
