"""The video-eval skill, its install and its host wrapper
(docs/runbook.md, "Video evaluation").

Video intake is retired: a video link or file gets the retired reply and
nothing is queued. What is left files judged ideas, links, notes and repos
into the intake index, in a temporary directory.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
import skill_install

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills/video-eval"
WRAPPER = REPO / "scripts/video-eval.sh"

_SPEC = importlib.util.spec_from_file_location("video", SKILL / "video.py")
video = importlib.util.module_from_spec(_SPEC)
sys.modules["video"] = video  # dataclasses looks its own module up here
_SPEC.loader.exec_module(video)

CODE = "DAbcdEFGhij"
REEL = f"https://www.instagram.com/reel/{CODE}/"
VID = "bQPU6UJ4iCw"
YT = f"https://www.youtube.com/watch?v={VID}"
TOMORROW = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()


def _stub(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(0o755)
    return path


def report_text(
    verdict: str = "accept",
    *,
    tests: str = "evidence pass, cost pass, goal-trace pass, no-overengineering pass",
    category: str = "dev-tooling",
    extra: str = "",
    claims: str = '"Agents cut costs by half" - Partly true. One vendor case. (vendor docs)',
    sections: list[str] | None = None,
) -> str:
    lines = {
        "accept": "Verdict: accept\nProject: the agent fleet",
        "park": f"Verdict: park\nRecheck: {TOMORROW}",
        "drop": "Verdict: drop\nReason: paid-funnel - It sells a course.",
    }[verdict]
    body = {
        "What it is": "A talk, 42s, Ukrainian; agents save money.",
        "Claims and how they hold": claims,
        "Useful for the goals": "The fleet's cost goal.",
        "Cost of adoption": "Two hours to try; no money.",
        "Verdict": f"Tests: {tests}\n{lines}\nNext step: try it on one job{extra}",
        "Confidence": "medium - automatic transcript, one source.",
        "Sources": f"{REEL}\nhttps://docs.example/agents",
    }
    names = sections or list(body)
    out = [
        "Title: Agents at half the cost",
        f"Category: {category}",
        "Gist: a pitch that agents halve costs",
    ]
    for name in names:
        out += ["", f"## {name}", body.get(name, "text")]
    return "\n".join(out) + "\n"


@pytest.fixture
def box(tmp_path, monkeypatch):
    env = {
        **os.environ,
        "INTAKE_DIR": str(tmp_path / "intake"),
        "JOBQ_DIR": str(tmp_path / "queue"),
    }
    env.pop("VIDEO_RUBRIC", None)
    monkeypatch.delenv("VIDEO_RUBRIC", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Box(env, tmp_path / "intake", tmp_path / "queue")


class Box:
    def __init__(self, env, root, queue):
        self.env, self.root, self.queue = env, root, queue

    def cli(self, *args: str, stdin: str | bytes | None = None, **extra):
        r = subprocess.run(
            [sys.executable, str(SKILL / "video.py"), *args],
            env={**self.env, **extra},
            input=stdin.encode() if isinstance(stdin, str) else stdin,
            capture_output=True,
            check=False,
        )
        r.stdout, r.stderr = r.stdout.decode(), r.stderr.decode()
        return r

    def index(self) -> list[dict]:
        return video.read_index(self.root)


# --- links -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arg,ident,share",
    [
        (REEL, CODE, False),
        (
            f"https://instagram.com/reel/{CODE}/?igsh=MWZ4eHh4&utm_source=ig",
            CODE,
            False,
        ),
        (f"http://m.instagram.com/reels/{CODE}/", CODE, False),
        (f"https://www.instagram.com/p/{CODE}/", CODE, False),
        (f"https://www.instagram.com/some.account/reel/{CODE}/", CODE, False),
        (f"https://instagr.am/reel/{CODE}/", CODE, False),
        (f"  {REEL} is this true?  ", CODE, False),
        ("https://www.instagram.com/share/reel/BAbcdEFgh/", "BAbcdEFgh", True),
        ("https://www.instagram.com/share/BAbcdEFgh/?igsh=x", "BAbcdEFgh", True),
    ],
)
def test_reel_links_are_parsed_to_their_shortcode(arg, ident, share):
    assert video.parse_link(arg) == video.Item("instagram", ident, share)


@pytest.mark.parametrize(
    "arg",
    [
        YT,
        f"https://youtube.com/watch?v={VID}&t=42s&si=abc",
        f"https://m.youtube.com/watch?feature=share&v={VID}",
        f"https://youtu.be/{VID}?si=x",
        f"https://www.youtube.com/shorts/{VID}",
        f"https://www.youtube.com/live/{VID}",
        f"youtube.com/embed/{VID}",
        f"{YT} worth it?",
    ],
)
def test_youtube_links_are_parsed_to_their_video_id(arg):
    item = video.parse_link(arg)
    assert item == video.Item("youtube", VID) and item.url == YT


@pytest.mark.parametrize(
    "arg",
    [
        "",
        "is this true?",
        "https://www.instagram.com.evil.com/reel/DAbcdEFGhij/",
        "https://instagram.com@evil.com/reel/DAbcdEFGhij/",
        "https://www.instagram.com/reels/audio/1234567890123/",
        "https://www.instagram.com/reel/short/",
        "https://www.youtube.com/watch?v=short",
        "https://www.youtube.com/@some_channel",
        "https://youtube.com.evil.com/watch?v=bQPU6UJ4iCw",
        "https://vimeo.com/123456",
        "javascript:alert(1)",
    ],
)
def test_anything_else_is_not_a_link(arg):
    assert video.parse_link(arg) is None


@pytest.mark.parametrize(
    "a,b",
    [
        (f"https://youtu.be/{VID}?si=x", YT),
        (f"https://instagram.com/x/reel/{CODE}/?igsh=1", REEL),
        (
            "HTTPS://WWW.Example.com/post/?utm_source=x&id=3#top",
            "https://example.com/post?id=3",
        ),
        ("example.com/a/", "https://example.com/a"),
    ],
)
def test_urls_are_normalized_for_matching(a, b):
    assert video.normalize_url(a) == b


def test_titles_match_without_case_or_punctuation_and_generic_ones_never():
    assert video.normalize_title("Agents: at HALF the cost!") == video.normalize_title(
        "agents at half the cost"
    )
    assert video.normalize_title("Video by some_account") == ""
    assert video.normalize_title("short") == ""


def _bumped_rubric(tmp_path) -> str:
    bumped = tmp_path / "rubric.md"
    bumped.write_text(
        (SKILL / "rubric.md").read_text().replace("version: 8\n", "version: 9\n", 1)
    )
    return str(bumped)


# --- ideas --------------------------------------------------------------------------

IDEA_SOURCE = "https://github.com/example/tool"


def idea_text(
    verdict: str = "accept",
    *,
    claim: str = "Claim: one tool replaces two scripts",
    source: str = f"Source: {IDEA_SOURCE}",
    title: str = "Title: One tool for both scripts",
    **kw,
) -> str:
    """A judged idea's report: the video template's, with its claim and source."""
    lines = report_text(verdict, **kw).splitlines()
    lines[0] = title
    return "\n".join([*lines[:3], claim, source, *lines[3:]]) + "\n"


def test_an_idea_is_filed_directly_as_its_own_kind(box):
    r = box.cli("idea", stdin=idea_text())
    assert r.returncode == 0, r.stderr
    rows = box.index()
    assert len(rows) == 1
    row = rows[0]
    assert (row["kind"], row["origin"], row["source"], row["verdict"]) == (
        "idea",
        "scout",
        IDEA_SOURCE,
        "accept",
    )
    assert row["rubric"] == f"v{video.load_rubric().version}"
    saved = box.root / row["report"]
    assert saved.parent == box.root / "reports/ideas"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    today = time.strftime("%Y-%m-%d", time.gmtime())
    assert saved.read_text().splitlines()[:6] == [
        "Title: One tool for both scripts",
        "Kind: idea | Category: dev-tooling | Origin: scout",
        f"Source: {IDEA_SOURCE}",
        f"Evaluated: {today} | Rubric: video-eval {row['rubric']} (claim-check)",
        "Gist: a pitch that agents halve costs",
        "Claim: one tool replaces two scripts",
    ]
    assert r.stdout.strip().splitlines() == [
        "One tool for both scripts",
        "idea · dev-tooling · accept -> the agent fleet: try it on one job",
        f"report: {saved}",
    ]
    assert not box.queue.exists()


def test_an_idea_is_always_filed_as_the_scout_and_takes_no_origin(box):
    assert box.cli("idea", stdin=idea_text()).returncode == 0
    assert box.index()[0]["origin"] == "scout"
    other = idea_text(source="Source: https://example.org/x")
    r = box.cli("idea", "--origin", "kit", stdin=other)
    assert r.returncode == 2
    assert len(box.index()) == 1


@pytest.mark.parametrize(
    "text,why",
    [
        (idea_text(claim=""), "no Claim: line"),
        (idea_text(source=""), "no Source: line"),
        (idea_text(source="Source: the vendor docs"), "http(s) link"),
        (
            idea_text(source=f"Source: {IDEA_SOURCE}/{'a' * 140}"),
            "at most 160 characters",
        ),
        (
            idea_text(source=f"Source: {IDEA_SOURCE}/{'a' * 300}"),
            "at most 160 characters",
        ),
        (idea_text(category="hobby"), "Category 'hobby' is not one of"),
        (
            idea_text("drop", extra="").replace("paid-funnel", "boring"),
            "drop needs Reason",
        ),
        (
            idea_text(
                tests="evidence fail, cost pass, goal-trace pass, no-overengineering pass"
            ),
            "accept needs every test passed",
        ),
    ],
)
def test_an_idea_off_the_rubric_is_rejected_and_nothing_is_filed(box, text, why):
    r = box.cli("idea", stdin=text)
    assert r.returncode == 3 and why in r.stderr, r.stderr
    assert box.index() == []


def test_an_idea_source_that_fills_an_index_cell_is_kept_whole(box):
    long = f"{IDEA_SOURCE}/" + "a" * (160 - len(IDEA_SOURCE) - 1)
    r = box.cli("idea", stdin=idea_text(source=f"Source: {long}"))
    assert r.returncode == 0, r.stderr
    assert box.index()[0]["source"] == long


def test_the_same_idea_filed_again_answers_with_its_earlier_verdict(box):
    box.cli("idea", stdin=idea_text("park"))
    again = idea_text("drop", source=f"Source: {IDEA_SOURCE}/?utm_source=x")
    r = box.cli("idea", stdin=again)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert "already judged" in lines[1] and f"park until {TOMORROW}" in lines[1]
    assert len(box.index()) == 1


def test_an_idea_with_an_earlier_items_title_is_its_duplicate(box):
    box.cli("idea", stdin=idea_text())
    other = "https://example.org/the-same-tool"
    r = box.cli("idea", stdin=idea_text(source=f"Source: {other}"))
    assert "already judged" in r.stdout
    rows = box.index()
    assert [(x["kind"], x["source"], x["verdict"], x["reason"]) for x in rows] == [
        ("idea", IDEA_SOURCE, "accept", ""),
        ("idea", other, "drop", "duplicate"),
    ]
    assert rows[1]["report"] == rows[0]["report"]


def test_an_idea_whose_source_was_judged_as_a_video_is_not_filed_again(box):
    # A row the index kept from before video intake was retired.
    old = {c: "x" for c in video.INDEX_COLUMNS} | {
        "kind": "video",
        "category": "dev-tooling",
        "source": YT,
        "verdict": "drop",
        "rubric": f"v{video.load_rubric().version}",
    }
    video.append_row(video.private_root(), old)
    r = box.cli("idea", stdin=idea_text(source=f"Source: https://youtu.be/{VID}"))
    assert "video · dev-tooling · already judged" in r.stdout
    assert len(box.index()) == 1


def test_an_idea_needs_a_rubric_that_has_the_idea_kind(box, tmp_path):
    old = tmp_path / "rubric.md"
    old.write_text(
        (SKILL / "rubric.md")
        .read_text()
        .replace("kinds: video, idea, link, note, repo\n", "kinds: video\n")
    )
    r = box.cli("idea", stdin=idea_text(), VIDEO_RUBRIC=str(old))
    assert r.returncode == 1 and "has no idea kind" in r.stderr
    assert box.index() == []


# --- links and articles -------------------------------------------------------------

ARTICLE = "https://example.org/blog/agents-at-work"


def link_text(
    verdict: str = "accept",
    *,
    source: str = f"Source: {ARTICLE}",
    title: str = "Title: Agents at work, a field report",
    **kw,
) -> str:
    """A judged link's report: the video template's, with its own link."""
    lines = report_text(verdict, **kw).splitlines()
    lines[0] = title
    return "\n".join([*lines[:3], source, *lines[3:]]) + "\n"


def test_a_link_is_filed_directly_as_its_own_kind(box):
    r = box.cli("link", "--origin", "firstmate", stdin=link_text())
    assert r.returncode == 0, r.stderr
    rows = box.index()
    assert len(rows) == 1
    row = rows[0]
    assert (row["kind"], row["origin"], row["source"], row["verdict"]) == (
        "link",
        "firstmate",
        ARTICLE,
        "accept",
    )
    assert row["rubric"] == f"v{video.load_rubric().version}"
    saved = box.root / row["report"]
    assert saved.parent == box.root / "reports/links"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    today = time.strftime("%Y-%m-%d", time.gmtime())
    assert saved.read_text().splitlines()[:6] == [
        "Title: Agents at work, a field report",
        "Kind: link | Category: dev-tooling | Origin: firstmate",
        f"Source: {ARTICLE}",
        f"Evaluated: {today} | Rubric: video-eval {row['rubric']} (standard)",
        "Gist: a pitch that agents halve costs",
        "",
    ]
    assert r.stdout.strip().splitlines() == [
        "Agents at work, a field report",
        "link · dev-tooling · accept -> the agent fleet: try it on one job",
        f"report: {saved}",
    ]
    assert not box.queue.exists()


def test_a_link_asked_to_be_checked_is_filed_in_claim_check(box):
    r = box.cli("link", "--origin", "kit", "--check", stdin=link_text())
    assert r.returncode == 0, r.stderr
    row = box.index()[0]
    assert row["origin"] == "kit"
    assert f"Rubric: video-eval {row['rubric']} (claim-check)" in (
        (box.root / row["report"]).read_text()
    )


def test_a_link_from_an_unknown_origin_is_refused(box):
    r = box.cli("link", "--origin", "someone", stdin=link_text())
    assert r.returncode == 1 and "unknown origin" in r.stderr
    assert box.index() == []


@pytest.mark.parametrize(
    "text,why",
    [
        (link_text(source=""), "no Source: line"),
        (link_text(source="Source: the blog post"), "http(s) link of the item"),
        (link_text(source=f"Source: {YT}"), "is a YouTube or Instagram video"),
        (link_text(source=f"Source: {REEL}"), "is a YouTube or Instagram video"),
        (
            link_text(source=f"Source: {ARTICLE}/{'a' * 140}"),
            "at most 160 characters",
        ),
        (link_text(category="hobby"), "Category 'hobby' is not one of"),
        (
            link_text(
                tests="evidence fail, cost pass, goal-trace pass, no-overengineering pass"
            ),
            "accept needs every test passed",
        ),
    ],
)
def test_a_link_off_the_rubric_is_rejected_and_nothing_is_filed(box, text, why):
    r = box.cli("link", "--origin", "firstmate", stdin=text)
    assert r.returncode == 3 and why in r.stderr, r.stderr
    assert box.index() == []


def test_the_same_link_filed_again_answers_with_its_earlier_verdict(box):
    box.cli("link", "--origin", "firstmate", stdin=link_text("park"))
    again = link_text("drop", source=f"Source: {ARTICLE}/?utm_source=x#top")
    r = box.cli("link", "--origin", "kit", stdin=again)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert "link · dev-tooling · already judged" in lines[1]
    assert f"park until {TOMORROW}" in lines[1]
    assert len(box.index()) == 1


def test_a_link_with_an_earlier_ideas_title_is_its_duplicate(box):
    box.cli("idea", stdin=idea_text())
    other = "https://example.org/one-tool"
    title = "Title: One tool for both scripts"
    r = box.cli(
        "link",
        "--origin",
        "firstmate",
        stdin=link_text(source=f"Source: {other}", title=title),
    )
    assert "idea · dev-tooling · already judged" in r.stdout
    rows = box.index()
    assert [(x["kind"], x["source"], x["verdict"], x["reason"]) for x in rows] == [
        ("idea", IDEA_SOURCE, "accept", ""),
        ("link", other, "drop", "duplicate"),
    ]
    assert rows[1]["report"] == rows[0]["report"]


def test_a_link_needs_a_rubric_that_has_the_link_kind(box, tmp_path):
    old = tmp_path / "rubric.md"
    old.write_text(
        (SKILL / "rubric.md")
        .read_text()
        .replace("kinds: video, idea, link, note, repo\n", "kinds: video, idea\n")
    )
    r = box.cli(
        "link", "--origin", "firstmate", stdin=link_text(), VIDEO_RUBRIC=str(old)
    )
    assert r.returncode == 1 and "has no link kind" in r.stderr
    assert box.index() == []


# --- text and voice notes ----------------------------------------------------------

NOTE_TEXT = "Run the nightly backups through the job queue instead of cron."


def note_text(
    verdict: str = "accept",
    *,
    note: str = f"Note: {NOTE_TEXT}",
    title: str = "Title: Backups on the job queue",
    **kw,
) -> str:
    """A judged text note's report: the video template's, with the note's text."""
    lines = report_text(verdict, **kw).splitlines()
    lines[0] = title
    return "\n".join([*lines[:3], note, *lines[3:]]) + "\n"


def _note_source(text: str) -> str:
    digest = hashlib.sha256(" ".join(text.split()).casefold().encode()).hexdigest()
    return f"note:{digest[:16]}"


def test_a_text_note_is_filed_directly_under_its_texts_digest(box):
    r = box.cli("note", "--origin", "kit", stdin=note_text())
    assert r.returncode == 0, r.stderr
    rows = box.index()
    assert len(rows) == 1
    row = rows[0]
    assert (row["kind"], row["origin"], row["source"], row["verdict"]) == (
        "note",
        "kit",
        _note_source(NOTE_TEXT),
        "accept",
    )
    saved = box.root / row["report"]
    assert saved.parent == box.root / "reports/notes"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    today = time.strftime("%Y-%m-%d", time.gmtime())
    assert saved.read_text().splitlines()[:7] == [
        "Title: Backups on the job queue",
        "Kind: note | Category: dev-tooling | Origin: kit",
        f"Source: {row['source']}",
        f"Evaluated: {today} | Rubric: video-eval {row['rubric']} (standard)",
        "Gist: a pitch that agents halve costs",
        f"Note: {NOTE_TEXT}",
        "",
    ]
    assert r.stdout.strip().splitlines() == [
        "Backups on the job queue",
        "note · dev-tooling · accept -> the agent fleet: try it on one job",
        f"report: {saved}",
    ]
    assert not box.queue.exists()


def test_a_note_asked_to_be_checked_is_filed_in_claim_check(box):
    r = box.cli("note", "--origin", "firstmate", "--check", stdin=note_text())
    assert r.returncode == 0, r.stderr
    row = box.index()[0]
    assert f"Rubric: video-eval {row['rubric']} (claim-check)" in (
        (box.root / row["report"]).read_text()
    )


def test_a_long_note_is_kept_whole_in_its_report(box):
    long = "word " * 300
    r = box.cli("note", "--origin", "kit", stdin=note_text(note=f"Note: {long}"))
    assert r.returncode == 0, r.stderr
    row = box.index()[0]
    assert f"Note: {long.strip()}\n" in (box.root / row["report"]).read_text()


@pytest.mark.parametrize(
    "text,why",
    [
        (note_text(note=""), "no Note: line"),
        (note_text(note="Note: " + "x" * 4097), "at most 4096 characters"),
        (note_text(category="hobby"), "Category 'hobby' is not one of"),
    ],
)
def test_a_note_off_the_rubric_is_rejected_and_nothing_is_filed(box, text, why):
    r = box.cli("note", "--origin", "kit", stdin=text)
    assert r.returncode == 3 and why in r.stderr, r.stderr
    assert box.index() == []


def test_a_note_from_an_unknown_origin_is_refused(box):
    r = box.cli("note", "--origin", "someone", stdin=note_text())
    assert r.returncode == 1 and "unknown origin" in r.stderr
    assert box.index() == []


def test_the_same_note_sent_again_answers_with_its_earlier_verdict(box):
    box.cli("note", "--origin", "kit", stdin=note_text("park"))
    again = note_text(
        "drop",
        note=f"Note:   {NOTE_TEXT.upper()} ",
        title="Title: Another title entirely",
    )
    r = box.cli("note", "--origin", "firstmate", stdin=again)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert "note · dev-tooling · already judged" in lines[1]
    assert f"park until {TOMORROW}" in lines[1]
    assert len(box.index()) == 1


def test_two_different_notes_sharing_a_title_are_judged_and_indexed_separately(box):
    other = "Move the weekly digest onto the same queue as well."
    first = box.cli("note", "--origin", "kit", stdin=note_text("park"))
    second = box.cli(
        "note", "--origin", "kit", stdin=note_text("drop", note=f"Note: {other}")
    )
    assert first.returncode == 0 and second.returncode == 0, second.stderr
    rows = box.index()
    assert [(r["source"], r["verdict"]) for r in rows] == [
        (_note_source(NOTE_TEXT), "park"),
        (_note_source(other), "drop"),
    ]
    assert "duplicate" not in [r["reason"] for r in rows]
    assert rows[0]["report"] != rows[1]["report"]
    assert "already judged" not in second.stdout


def test_a_judged_note_is_not_matched_by_a_later_links_title(box):
    box.cli("note", "--origin", "kit", stdin=note_text("park"))
    r = box.cli(
        "link",
        "--origin",
        "kit",
        stdin=link_text(title="Title: Backups on the job queue"),
    )
    assert r.returncode == 0, r.stderr
    assert "already judged" not in r.stdout
    assert [row["kind"] for row in box.index()] == ["note", "link"]


def test_a_note_needs_a_rubric_that_has_the_note_kind(box, tmp_path):
    old = tmp_path / "rubric.md"
    old.write_text(
        (SKILL / "rubric.md")
        .read_text()
        .replace("kinds: video, idea, link, note, repo\n", "kinds: video, idea, link\n")
    )
    r = box.cli("note", "--origin", "kit", stdin=note_text(), VIDEO_RUBRIC=str(old))
    assert r.returncode == 1 and "has no note kind" in r.stderr
    assert box.index() == []


# --- repos and tools ----------------------------------------------------------------

REPO = "https://github.com/example/agent-runner"


def repo_text(
    verdict: str = "accept",
    *,
    source: str = f"Source: {REPO}",
    title: str = "Title: agent-runner, a job runner for agents",
    **kw,
) -> str:
    """A judged repo's report: a link's, with the repo's own link."""
    return link_text(verdict, source=source, title=title, **kw)


def test_a_repo_is_filed_directly_as_its_own_kind(box):
    r = box.cli("repo", "--origin", "firstmate", stdin=repo_text())
    assert r.returncode == 0, r.stderr
    rows = box.index()
    assert len(rows) == 1
    row = rows[0]
    assert (row["kind"], row["origin"], row["source"], row["verdict"]) == (
        "repo",
        "firstmate",
        REPO,
        "accept",
    )
    assert row["rubric"] == f"v{video.load_rubric().version}"
    saved = box.root / row["report"]
    assert saved.parent == box.root / "reports/repos"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    today = time.strftime("%Y-%m-%d", time.gmtime())
    assert saved.read_text().splitlines()[:5] == [
        "Title: agent-runner, a job runner for agents",
        "Kind: repo | Category: dev-tooling | Origin: firstmate",
        f"Source: {REPO}",
        f"Evaluated: {today} | Rubric: video-eval {row['rubric']} (standard)",
        "Gist: a pitch that agents halve costs",
    ]
    assert r.stdout.strip().splitlines() == [
        "agent-runner, a job runner for agents",
        "repo · dev-tooling · accept -> the agent fleet: try it on one job",
        f"report: {saved}",
    ]
    assert not box.queue.exists()


def test_a_tool_homepage_asked_to_be_checked_is_filed_in_claim_check(box):
    page = "https://tool.example.com/"
    r = box.cli(
        "repo", "--origin", "kit", "--check", stdin=repo_text(source=f"Source: {page}")
    )
    assert r.returncode == 0, r.stderr
    row = box.index()[0]
    assert (row["kind"], row["origin"]) == ("repo", "kit")
    assert f"Rubric: video-eval {row['rubric']} (claim-check)" in (
        (box.root / row["report"]).read_text()
    )


def test_a_repo_from_an_unknown_origin_is_refused(box):
    r = box.cli("repo", "--origin", "someone", stdin=repo_text())
    assert r.returncode == 1 and "unknown origin" in r.stderr
    assert box.index() == []


@pytest.mark.parametrize(
    "text,why",
    [
        (repo_text(source=""), "no Source: line"),
        (repo_text(source="Source: the repo"), "http(s) link of the item"),
        (repo_text(source=f"Source: {YT}"), "is a YouTube or Instagram video"),
        (repo_text(source=f"Source: {REPO}/{'a' * 140}"), "at most 160 characters"),
        (repo_text(category="hobby"), "Category 'hobby' is not one of"),
    ],
)
def test_a_repo_off_the_rubric_is_rejected_and_nothing_is_filed(box, text, why):
    r = box.cli("repo", "--origin", "firstmate", stdin=text)
    assert r.returncode == 3 and why in r.stderr, r.stderr
    assert box.index() == []


def test_a_repo_sent_before_as_a_link_answers_with_that_verdict(box):
    box.cli(
        "link", "--origin", "kit", stdin=link_text("park", source=f"Source: {REPO}")
    )
    again = repo_text("drop", source=f"Source: {REPO}/?utm_source=x#readme")
    r = box.cli("repo", "--origin", "firstmate", stdin=again)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert "link · dev-tooling · already judged" in lines[1]
    assert f"park until {TOMORROW}" in lines[1]
    assert len(box.index()) == 1


def test_a_repo_that_is_an_earlier_ideas_source_answers_with_its_verdict(box):
    box.cli("idea", stdin=idea_text())
    r = box.cli(
        "repo", "--origin", "kit", stdin=repo_text(source=f"Source: {IDEA_SOURCE}")
    )
    assert r.returncode == 0, r.stderr
    assert "idea · dev-tooling · already judged" in r.stdout
    assert [row["kind"] for row in box.index()] == ["idea"]


def test_a_repo_needs_a_rubric_that_has_the_repo_kind(box, tmp_path):
    old = tmp_path / "rubric.md"
    old.write_text(
        (SKILL / "rubric.md")
        .read_text()
        .replace(
            "kinds: video, idea, link, note, repo\n", "kinds: video, idea, link, note\n"
        )
    )
    r = box.cli(
        "repo", "--origin", "firstmate", stdin=repo_text(), VIDEO_RUBRIC=str(old)
    )
    assert r.returncode == 1 and "has no repo kind" in r.stderr
    assert box.index() == []


# --- the report ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,why",
    [
        (link_text(category="cooking"), "Category 'cooking' is not one of"),
        (
            link_text(sections=["What it is", "Verdict", "Confidence", "Sources"]),
            "the sections must be exactly, in order",
        ),
        (
            link_text(tests="evidence pass, cost pass"),
            "Tests: must give pass or fail",
        ),
        (
            link_text(
                tests="evidence fail, cost pass, goal-trace pass, no-overengineering pass"
            ),
            "accept needs every test passed",
        ),
        (
            link_text("park").replace(TOMORROW, "2020-01-01"),
            "park needs a Recheck: YYYY-MM-DD date after today",
        ),
        (
            link_text("drop").replace("paid-funnel - It sells a course.", "scam"),
            "drop needs Reason: <code> - <one sentence>",
        ),
        (
            link_text().replace("Project: the agent fleet\n", ""),
            "accept needs a Project: line",
        ),
        (
            link_text().replace("medium - automatic", "fairly sure - automatic"),
            "Confidence must start with one of",
        ),
        (link_text().replace("Gist: ", "Summary: "), "the header has no Gist: line"),
    ],
    ids=[
        "category",
        "sections",
        "tests",
        "accept-failed-test",
        "park-past",
        "drop-reason",
        "accept-project",
        "confidence",
        "gist",
    ],
)
def test_a_report_off_the_rubric_is_rejected_and_nothing_is_filed(box, text, why):
    r = box.cli("link", "--origin", "firstmate", stdin=text)
    assert r.returncode == 3 and why in r.stderr, r.stderr
    assert box.index() == []


def test_a_long_report_is_cut_to_the_cap_with_a_marker(box):
    claims = "\n".join(f'"Claim {i}" - Holds up. ' + "why " * 30 for i in range(40))
    r = box.cli("link", "--origin", "firstmate", stdin=link_text(claims=claims))
    assert r.returncode == 0, r.stderr
    text = (box.root / box.index()[0]["report"]).read_text()
    rubric = video.load_rubric()
    # The cap is the judge's body; the stamp adds three header lines.
    assert len(text.splitlines()) <= rubric.list("max-lines") + 3
    assert video.CUT in text
    assert "Next step: try it on one job" in text  # the verdict is never cut


# --- the index ------------------------------------------------------------------------


def test_the_index_is_appended_once_per_source_and_rubric_version(box):
    root = video.private_root()
    row = {c: "x" for c in video.INDEX_COLUMNS} | {"source": YT, "rubric": "v1"}
    assert video.append_row(root, row) is True
    assert video.append_row(root, row | {"verdict": "drop"}) is False
    assert video.append_row(root, row | {"rubric": "v2"}) is True
    text = (root / "index.md").read_text()
    assert text.count("# Intake index") == 1
    assert [r["rubric"] for r in video.read_index(root)] == ["v1", "v2"]
    assert stat.S_IMODE((root / "index.md").stat().st_mode) == 0o600


def test_index_cells_cannot_break_the_table(box):
    root = video.private_root()
    row = {c: "a | b\nc" for c in video.INDEX_COLUMNS}
    video.append_row(root, row)
    assert video.read_index(root)[0]["title"] == "a / b c"


def test_the_index_columns_carry_the_intake_fields(box):
    text = link_text("drop", category="finance")
    assert box.cli("link", "--origin", "firstmate", stdin=text).returncode == 0
    row = box.index()[0]
    assert row == {
        "date": time.strftime("%Y-%m-%d", time.gmtime()),
        "kind": "link",
        "origin": "firstmate",
        "category": "finance",
        "source": ARTICLE,
        "title": "Agents at work, a field report",
        "gist": "a pitch that agents halve costs",
        "verdict": "drop",
        "reason": "paid-funnel",
        "project": "",
        "recheck": "",
        "next step or why": "It sells a course.",
        "rubric": "v8",
        "report": row["report"],
    }
    assert box.cli("index").stdout.startswith("# Intake index")


def test_an_item_judged_under_an_older_rubric_is_judged_again(box, tmp_path):
    box.cli("link", "--origin", "firstmate", stdin=link_text("drop"))
    bumped = _bumped_rubric(tmp_path)
    r = box.cli(
        "link", "--origin", "firstmate", stdin=link_text("park"), VIDEO_RUBRIC=bumped
    )
    assert r.returncode == 0, r.stderr
    assert "already judged" not in r.stdout
    assert [(row["rubric"], row["verdict"]) for row in box.index()] == [
        ("v8", "drop"),
        ("v9", "park"),
    ]
    saved = box.root / box.index()[1]["report"]
    assert "| Rubric: video-eval v9 (standard)" in saved.read_text()


# --- video intake, retired ------------------------------------------------------------


@pytest.mark.parametrize(
    "text,ident",
    [
        (YT, VID),
        (f"  https://youtu.be/{VID}?si=x\n", VID),
        (f"https://www.youtube.com/shorts/{VID}", VID),
        (f"HTTPS://M.YOUTUBE.COM/watch?v={VID}", VID),
        (f"https://youtu.be:443/{VID}", VID),
        (REEL, CODE),
        (f"https://instagram.com/reel/{CODE}/?igsh=MWZ4eHh4", CODE),
        ("https://www.instagram.com/share/reel/BAbcdEFgh/", "BAbcdEFgh"),
    ],
)
def test_the_door_takes_a_message_that_is_one_bare_link(text, ident):
    assert video.door_link(text).ident == ident


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        f"{REEL} is this true?",
        f"is this true? {REEL}",
        f"{YT} {REEL}",
        f"{YT}\n{REEL}",
        f"{YT}\tx",
        f"youtube.com/watch?v={VID}",
        f"www.youtube.com/watch?v={VID}",
        f"ftp://youtu.be/{VID}",
        f"https://user@youtu.be/{VID}",
        f"https://user:pw@www.youtube.com/watch?v={VID}",
        f"https://evil.com\\@youtu.be/{VID}",
        f"https://youtu.be:8080/{VID}",
        f"https://youtu.be:99999/{VID}",
        f"https://youtu.be.evil.com/{VID}",
        f"https://youtu.be/{VID}​",
        f"https://youtu.be/{VID}?x=" + "a" * 2100,
        "https://vimeo.com/123456",
        "https://www.youtube.com/@some_channel",
        "--check",
        "/tmp/clip.mp4",
    ],
)
def test_the_door_leaves_anything_else_to_the_model(text):
    assert video.door_link(text) is None


def _nothing_queued_or_stored(box) -> None:
    assert not box.queue.exists()
    assert not box.root.exists()


@pytest.mark.parametrize(
    "args",
    [
        [REEL],
        [YT],
        [f"https://youtu.be/{VID}?si=x"],
        ["https://www.instagram.com/share/reel/BAbcdEFgh/"],
        [f"{REEL} is this true?"],
        [YT, "--check"],
        [YT, "--origin", "firstmate"],
        ["door", REEL],
        ["door", f" {YT} "],
    ],
)
def test_a_video_link_gets_the_retired_reply_and_creates_no_job(box, args):
    r = box.cli(*args)
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"{video.RETIRED}\n"
    assert "video intake is retired" in r.stdout
    _nothing_queued_or_stored(box)


@pytest.mark.parametrize("cmd", [["door-file"], []])
def test_a_video_file_gets_the_retired_reply_and_is_left_alone(box, tmp_path, cmd):
    clip = tmp_path / "0d3c-uuid.mp4"
    clip.write_bytes(b"some video")
    r = box.cli(*cmd, str(clip))
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"{video.RETIRED}\n"
    assert "video intake is retired" in r.stdout
    assert clip.read_bytes() == b"some video"
    _nothing_queued_or_stored(box)


@pytest.mark.parametrize(
    "args",
    [
        ["enqueue", YT],
        ["run", "video-x"],
        ["report", "video-x"],
        ["status", "video-x"],
        ["ingest", "clip.mp4"],
        ["voice", "memo.ogg"],
    ],
)
def test_the_queue_commands_are_gone(box, args):
    r = box.cli(*args, stdin=b"x")
    assert r.returncode == 2 and "usage" in r.stderr
    _nothing_queued_or_stored(box)


@pytest.mark.parametrize("text", [f"{REEL} is this true?", "--check", "hello", ""])
def test_the_door_leaves_what_is_not_one_bare_link_to_the_model(box, text):
    r = box.cli("door", text)
    assert r.returncode == 2 and r.stdout == "" and "not for the door" in r.stderr
    _nothing_queued_or_stored(box)


def test_the_door_refuses_a_link_a_directory_another_type_or_a_missing_file(
    box, tmp_path
):
    real = tmp_path / "real.mp4"
    real.write_bytes(b"v")
    (tmp_path / "link.mp4").symlink_to(real)
    (tmp_path / "dir.mp4").mkdir()
    (tmp_path / "notes.txt").write_text("x")
    for name in ("link.mp4", "dir.mp4", "notes.txt", "missing.mp4"):
        r = box.cli("door-file", str(tmp_path / name))
        assert r.returncode == 2 and "not for the door" in r.stderr, name
    _nothing_queued_or_stored(box)


# --- retention -------------------------------------------------------------------------


def _age(path: Path, days: float, now: float) -> None:
    t = now - days * 86400
    os.utime(path, (t, t))


def test_prune_deletes_old_transcripts_and_waiting_files_never_reports(tmp_path):
    now = time.time()
    root = tmp_path
    for sub in ("transcripts", "inbox", "reports"):
        (root / sub).mkdir()
    for rel, days in [
        ("transcripts/old.txt", 15),
        ("transcripts/new.txt", 13),
        ("inbox/old.mp4", 15),
        ("reports/old.v1.md", 400),
        ("index.md", 400),
    ]:
        (root / rel).write_text("x")
        _age(root / rel, days, now)
    (root / "work-dead").mkdir()
    _age(root / "work-dead", 2, now)
    (root / "work-live").mkdir()
    video.prune(root, 14, now)
    left = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    assert left == [
        "inbox",
        "index.md",
        "reports",
        "reports/old.v1.md",
        "transcripts",
        "transcripts/new.txt",
        "work-live",
    ]


# --- the command line and the skill file ------------------------------------------------


@pytest.mark.parametrize("arg", ["hello", "https://vimeo.com/123456"])
def test_anything_but_a_link_or_a_file_is_a_usage_error(box, arg):
    r = box.cli(arg)
    assert r.returncode == 2 and "not a YouTube or Instagram video link" in r.stderr
    assert not box.queue.exists()


@pytest.mark.parametrize("args", [[], ["run", "x"], ["run", "a", "b"], [REEL, REEL]])
def test_wrong_arguments_are_a_usage_error(box, args):
    r = box.cli(*args)
    assert r.returncode == 2 and "usage" in r.stderr


def test_skill_frontmatter_parses_into_the_name_and_bins_openclaw_reads():
    meta = yaml.safe_load((SKILL / "SKILL.md").read_text().split("---")[1])
    assert meta["name"] == "video-eval"
    assert meta["metadata"]["openclaw"]["requires"]["bins"] == ["python3"]


def test_the_rubric_carries_the_intake_lists_and_the_four_tests():
    rubric = video.load_rubric()
    assert rubric.version == 8
    assert rubric.list("kinds") == ["video", "idea", "link", "note", "repo"]
    assert rubric.list("categories") == [
        "persona",
        "channels",
        "finance",
        "dev-tooling",
        "home",
        "other",
    ]
    assert rubric.list("verdicts") == ["adopt", "accept", "park", "drop"]
    assert rubric.list("drop-reasons") == [
        "duplicate",
        "already-have",
        "no-evidence",
        "policy-risk",
        "off-goal",
        "paid-funnel",
        "other",
    ]
    assert rubric.list("tests") == [
        "evidence",
        "cost",
        "goal-trace",
        "no-overengineering",
    ]


def test_the_rubric_template_is_a_shape_the_validator_accepts():
    rubric = video.load_rubric()
    template = rubric.path.read_text().split("```")[1]
    headings = [ln for ln in template.splitlines() if ln.startswith("## ")]
    filled = report_text(sections=[h[3:] for h in headings])
    report, errors = video.parse_report(filled, rubric, datetime.date.today())
    assert errors == []
    assert [n for n, _ in report.sections] == rubric.list("sections")


def test_adopt_needs_every_test_passed_and_no_project():
    rubric = video.load_rubric()
    body = [
        "Tests: evidence pass, cost pass, goal-trace pass, no-overengineering pass",
        "Verdict: adopt",
        "Next step: install the app and run one session",
    ]
    v, errors = video._verdict(body, rubric, datetime.date(2026, 11, 9))
    assert errors == [] and v["verdict"] == "adopt"
    failed = [body[0].replace("cost pass", "cost fail"), *body[1:]]
    _, errors = video._verdict(failed, rubric, datetime.date(2026, 11, 9))
    assert errors == [
        "adopt needs every test passed; a failed test is a park or a drop"
    ]


# --- the install (a row of scripts/skills/manifest.yaml, issue 912) --------------------------


def _install(tmp_path, *, workspace=True, mode=("apply", "--no-check"), **env):
    state = tmp_path / "state"
    ws = state / "agents/kit/workspace"
    if workspace:
        ws.mkdir(parents=True, exist_ok=True)
    state.mkdir(exist_ok=True)
    return skill_install.install(
        tmp_path, "video-eval", state, mode=mode, **env
    ), ws / "skills"


def test_the_declared_skill_installs_into_kits_workspace(tmp_path):
    r, skills = _install(tmp_path)
    assert r.returncode == 0, r.stderr
    for name in ("SKILL.md", "video.py", "rubric.md"):
        assert (skills / "video-eval" / name).read_bytes() == (
            SKILL / name
        ).read_bytes()
    assert os.access(skills / "video-eval/video.py", os.X_OK)


def test_the_install_skips_a_box_without_kit_and_succeeds(tmp_path):
    r, skills = _install(tmp_path, workspace=False)
    assert r.returncode == 0 and "skip, no workspace for agent kit" in r.stdout
    assert not skills.exists()


def test_a_missing_tool_is_drift_for_the_check(tmp_path):
    assert _install(tmp_path)[0].returncode == 0
    r, _ = _install(tmp_path, mode=("--check",), FAKE_INELIGIBLE="video-eval")
    assert r.returncode == 1
    assert "not eligible (missing bins whisper)" in r.stdout


# --- the host wrapper ----------------------------------------------------------------------


WRAPPER_DOCKER = r"""#!/bin/sh
echo "docker $*" >> "$DOCKER_LOG"
case "$1" in
  ps) echo gw1 ;;
  exec)
    case "$*" in
      *" idea"*) n=$(wc -c); echo "got $n bytes" >> "$DOCKER_LOG"; echo "report: /home/node/.life-state/intake/reports/ideas/idea-x.v2.md" ;;
      *" link "*) n=$(wc -c); echo "got $n bytes" >> "$DOCKER_LOG"; echo "report: /home/node/.life-state/intake/reports/links/link-x.v5.md" ;;
      *" note "*) n=$(wc -c); echo "got $n bytes" >> "$DOCKER_LOG"; echo "report: /home/node/.life-state/intake/reports/notes/note-x.v5.md" ;;
      *" repo "*) n=$(wc -c); echo "got $n bytes" >> "$DOCKER_LOG"; echo "report: /home/node/.life-state/intake/reports/repos/repo-x.v5.md" ;;
      *) echo "ran" ;;
    esac ;;
esac
"""


def _wrapper(tmp_path, *args, stdin=None, **extra):
    log = tmp_path / "docker.log"
    log.write_text("")
    docker = _stub(tmp_path / "docker", WRAPPER_DOCKER)
    r = subprocess.run(
        ["bash", str(WRAPPER), *args],
        env={**os.environ, "DOCKER": str(docker), "DOCKER_LOG": str(log), **extra},
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    return r, log.read_text().splitlines()


SCRIPT = "/home/node/.openclaw/agents/kit/workspace/skills/video-eval/video.py"


def test_the_wrapper_files_an_idea_from_a_file_or_stdin(tmp_path):
    report = tmp_path / "idea.txt"
    report.write_text("12345")
    for args, stdin in ((["idea", str(report)], None), (["idea"], "123")):
        r, calls = _wrapper(tmp_path, *args, stdin=stdin, VIDEO_EVAL_ORIGIN="kit")
        assert r.returncode == 0, r.stderr
        assert f"docker exec -i gw1 python3 {SCRIPT} idea" in calls
        assert f"got {len(stdin or '12345')} bytes" in calls
        assert r.stdout.strip() == (
            "report: /var/lib/lifekit/intake/reports/ideas/idea-x.v2.md"
        )


def test_the_wrapper_files_a_link_as_its_origin_from_a_file_or_stdin(tmp_path):
    report = tmp_path / "link.txt"
    report.write_text("12345")
    for args, stdin in (
        (["link", str(report)], None),
        (["link", "--check"], "123"),
        (["link", "--check", str(report)], None),
    ):
        r, calls = _wrapper(tmp_path, *args, stdin=stdin)
        assert r.returncode == 0, r.stderr
        check = " --check" if "--check" in args else ""
        assert (
            f"docker exec -i gw1 python3 {SCRIPT} link --origin firstmate{check}"
            in calls
        )
        assert f"got {len(stdin or '12345')} bytes" in calls
        assert r.stdout.strip() == (
            "report: /var/lib/lifekit/intake/reports/links/link-x.v5.md"
        )
    r, calls = _wrapper(tmp_path, "link", str(report), VIDEO_EVAL_ORIGIN="kit")
    assert f"docker exec -i gw1 python3 {SCRIPT} link --origin kit" in calls


def test_the_wrapper_refuses_a_missing_link_report(tmp_path):
    r, _ = _wrapper(tmp_path, "link", str(tmp_path / "nope.txt"))
    assert r.returncode == 1 and "no such file" in r.stderr


def test_the_wrapper_files_a_text_note_as_its_origin_from_a_file_or_stdin(tmp_path):
    report = tmp_path / "note.txt"
    report.write_text("12345")
    for args, stdin in (
        (["note", str(report)], None),
        (["note", "--check"], "123"),
    ):
        r, calls = _wrapper(tmp_path, *args, stdin=stdin)
        assert r.returncode == 0, r.stderr
        check = " --check" if "--check" in args else ""
        assert (
            f"docker exec -i gw1 python3 {SCRIPT} note --origin firstmate{check}"
            in calls
        )
        assert f"got {len(stdin or '12345')} bytes" in calls
        assert r.stdout.strip() == (
            "report: /var/lib/lifekit/intake/reports/notes/note-x.v5.md"
        )
    r, _ = _wrapper(tmp_path, "note", str(tmp_path / "nope.txt"))
    assert r.returncode == 1 and "no such file" in r.stderr


def test_the_wrapper_files_a_repo_as_its_origin_from_a_file_or_stdin(tmp_path):
    report = tmp_path / "repo.txt"
    report.write_text("12345")
    for args, stdin in (
        (["repo", str(report)], None),
        (["repo", "--check"], "123"),
    ):
        r, calls = _wrapper(tmp_path, *args, stdin=stdin)
        assert r.returncode == 0, r.stderr
        check = " --check" if "--check" in args else ""
        assert (
            f"docker exec -i gw1 python3 {SCRIPT} repo --origin firstmate{check}"
            in calls
        )
        assert f"got {len(stdin or '12345')} bytes" in calls
        assert r.stdout.strip() == (
            "report: /var/lib/lifekit/intake/reports/repos/repo-x.v5.md"
        )
    r, calls = _wrapper(tmp_path, "repo", str(report), VIDEO_EVAL_ORIGIN="kit")
    assert f"docker exec -i gw1 python3 {SCRIPT} repo --origin kit" in calls
    r, _ = _wrapper(tmp_path, "repo", str(tmp_path / "nope.txt"))
    assert r.returncode == 1 and "no such file" in r.stderr


def test_the_wrapper_prints_host_paths(tmp_path):
    report = tmp_path / "idea.txt"
    report.write_text("12345")
    r, _ = _wrapper(tmp_path, "idea", str(report))
    assert r.stdout.strip() == (
        "report: /var/lib/lifekit/intake/reports/ideas/idea-x.v2.md"
    )


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["bogus"],
        ["enqueue", YT],
        ["backfill", "clip.mp4"],
        ["report", "video-x"],
        ["status", "video-x"],
        ["voice", "memo.ogg"],
        ["idea", "a", "b"],
        ["link", "a", "b"],
        ["repo", "a", "b"],
    ],
)
def test_the_wrapper_usage(tmp_path, args):
    r, calls = _wrapper(tmp_path, *args)
    assert r.returncode == 2
    assert not [c for c in calls if c.startswith("docker exec")]


# --- the envelope and the receipt ----------------------------------------------------

ENV_FLAGS = (
    "--owner",
    "firstmate",
    "--class",
    "dev",
    "--acceptance",
    "the verdict is in the intake index",
    "--thread",
    "scout-batch-7",
)


def _receipt(r) -> dict:
    """The receipt is the last line of stdout, one JSON object."""
    return json.loads(r.stdout.splitlines()[-1])


def test_an_idea_with_the_envelope_prints_the_receipt_and_keeps_the_envelope(box):
    r = box.cli("idea", *ENV_FLAGS, stdin=idea_text())
    assert r.returncode == 0, r.stderr
    row = box.index()[0]
    saved = box.root / row["report"]
    lines = r.stdout.splitlines()
    assert lines[:3] == [
        "One tool for both scripts",
        "idea · dev-tooling · accept -> the agent fleet: try it on one job",
        f"report: {saved}",
    ]
    assert json.loads(lines[3]) == {
        "id": saved.name.split(".")[0],
        "url": str(saved),
        "state": "completed",
    }
    kept = json.loads(saved.with_name(saved.name + ".envelope.json").read_text())
    assert kept["envelope"]["origin"] == "scout"  # an idea is always the scout's
    assert kept["envelope"]["fingerprint"] == IDEA_SOURCE
    assert kept["count"] == 1


def test_the_same_idea_filed_again_returns_its_receipt_and_counts_it(box):
    first = box.cli("idea", *ENV_FLAGS, stdin=idea_text())
    again = box.cli("idea", *ENV_FLAGS, stdin=idea_text())
    assert _receipt(again) == _receipt(first)
    assert len(box.index()) == 1
    saved = box.root / box.index()[0]["report"]
    kept = json.loads(saved.with_name(saved.name + ".envelope.json").read_text())
    assert kept["count"] == 2 and kept["latest"]["origin"] == "scout"


def test_an_idea_missing_an_envelope_field_is_refused_and_not_filed(box):
    r = box.cli("idea", "--owner", "firstmate", "--class", "dev", stdin=idea_text())
    assert r.returncode == 2 and "envelope missing: acceptance" in r.stderr
    assert box.index() == []


def test_an_idea_without_the_envelope_prints_no_receipt(box):
    r = box.cli("idea", stdin=idea_text())
    assert r.returncode == 0 and len(r.stdout.splitlines()) == 3
    saved = box.root / box.index()[0]["report"]
    assert not saved.with_name(saved.name + ".envelope.json").exists()


@pytest.mark.parametrize("cmd", ["link", "note", "repo"])
def test_a_directly_filed_item_takes_the_envelope_and_returns_a_receipt(box, cmd):
    text = {"link": link_text, "note": note_text, "repo": repo_text}[cmd]()
    r = box.cli(cmd, "--origin", "firstmate", *ENV_FLAGS, stdin=text)
    assert r.returncode == 0, r.stderr
    receipt = _receipt(r)
    assert receipt["state"] == "completed" and receipt["id"].startswith(f"{cmd}-")
    assert Path(receipt["url"]).is_file()


def test_the_wrapper_passes_the_envelope_to_idea(tmp_path):
    report = tmp_path / "idea.txt"
    report.write_text("12345")
    for args in (["idea", *ENV_FLAGS, str(report)], ["idea", str(report), *ENV_FLAGS]):
        r, calls = _wrapper(tmp_path, *args)
        assert r.returncode == 0, r.stderr
        assert (
            f"docker exec -i gw1 python3 {SCRIPT} idea {' '.join(ENV_FLAGS)}" in calls
        )
        assert "got 5 bytes" in calls


def test_the_wrapper_passes_the_envelope_to_link_after_the_origin(tmp_path):
    r, calls = _wrapper(tmp_path, "link", "--check", *ENV_FLAGS, stdin="123")
    assert r.returncode == 0, r.stderr
    assert (
        f"docker exec -i gw1 python3 {SCRIPT} link --origin firstmate --check "
        f"{' '.join(ENV_FLAGS)}" in calls
    )


def test_the_wrapper_refuses_an_envelope_flag_with_no_value(tmp_path):
    r, _ = _wrapper(tmp_path, "idea", "--owner")
    assert r.returncode == 2
