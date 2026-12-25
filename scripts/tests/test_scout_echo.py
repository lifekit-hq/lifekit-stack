"""scout_echo: the candidate line's feed, date, summary and first category.

Split from test_scout_fetch.py, which the standard's 1000-line limit leaves no room in.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/scout"


def load_scout_echo():
    import sys

    sys.path.insert(0, str(DIR))
    try:
        import scout_echo
    finally:
        sys.path.remove(str(DIR))
    return scout_echo


def test_scout_echo_prints_feed_date_and_the_echo_line(capsys):
    import calendar
    import time

    scout_echo = load_scout_echo()
    feed = {"name": "web:b"}
    when = time.strptime("2026-11-26 10:00:00", "%Y-%m-%d %H:%M:%S")
    assert scout_echo.output(
        "web:b",
        "https://x.test/1",
        "A\ttab\nand newline",
        feed=feed,
        item={"updated_parsed": when},
    )
    scout_echo.output("web:b", "u", feed=feed, item={"updated_parsed": 1700000000.5})
    scout_echo.output("web:b", "u", feed=feed, item={})
    scout_echo.output("web:b", "u", feed={**feed, "catchup": True}, item={})
    assert capsys.readouterr().out.splitlines() == [
        f"web:b\t{calendar.timegm(when)}\tweb:b https://x.test/1 'A tab and newline'",
        "web:b\t1700000000\tweb:b u",
        "web:b\t0\tweb:b u",
    ]


def test_scout_echo_adds_the_feed_summary_and_first_category_to_the_line(capsys):
    """Captain (LIS-404): the brief judges a launch by its summary, not the title alone."""
    import shlex

    scout_echo = load_scout_echo()
    feed = {"name": "web:openai-news"}
    summary = (
        "<p>Meet <b>Skydive</b> &amp; its\ttabs.</p>\n<p>" + "x" * 300 + "</p>\x07"
    )
    scout_echo.output(
        "web:openai-news",
        "https://openai.com/index/meet-skydive",
        "Meet Skydive",
        feed=feed,
        item={
            "updated_parsed": 1700000000,
            "summary": summary,
            "tags": [{"term": "Product"}, {"term": "Other"}],
        },
    )
    (out,) = capsys.readouterr().out.splitlines()
    assert "\t" not in out.split("\t", 2)[2] and "\x07" not in out
    fields = shlex.split(out.split("\t", 2)[2])
    assert fields[:3] == [
        "web:openai-news",
        "https://openai.com/index/meet-skydive",
        "Meet Skydive",
    ]
    assert fields[3].startswith("summary=Meet Skydive & its tabs. xxx")
    assert len(fields[3]) - len("summary=") == 200 and fields[3].endswith("…")
    assert fields[4] == "category=Product"


def test_scout_echo_survives_items_without_or_with_odd_summary_and_tags(capsys):
    scout_echo = load_scout_echo()
    feed = {"name": "web:b"}
    for item in (
        {"summary": None, "tags": None},
        {"summary": "   ", "tags": []},
        {"summary": 7, "tags": [{}]},
        {"tags": ["plain"]},
        None,
    ):
        scout_echo.output("web:b", "u", "T", feed=feed, item=item)
    lines = [ln.split("\t", 2)[2] for ln in capsys.readouterr().out.splitlines()]
    assert lines == [
        "web:b u T",
        "web:b u T",
        "web:b u T",
        "web:b u T category=plain",
        "web:b u T",
    ]


def test_a_summary_line_still_orders_by_feed_and_keeps_its_source_tag(tmp_path):
    """The Freshness rule and scout_order read the first token as the source tag."""
    scout_echo = load_scout_echo()
    import io
    import contextlib
    import subprocess
    import sys

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        scout_echo.output(
            "web:a",
            "https://x.test/1",
            "One",
            feed={"name": "web:a"},
            item={
                "updated_parsed": 1700000100,
                "summary": "tab\there",
                "tags": [{"term": "News"}],
            },
        )
    r = subprocess.run(
        [
            sys.executable,
            str(DIR / "scout_order.py"),
            "order",
            "agentic",
            "60",
            str(tmp_path / "over"),
        ],
        input=buf.getvalue(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    assert (
        r.stdout
        == "agentic\tweb:a https://x.test/1 One 'summary=tab here' category=News\n"
    )
