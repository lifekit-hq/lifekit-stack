"""The scout's quiet-feed alert (scripts/scout/scout_order.py quiet, run by scout-fetch.sh).

What this file pins: a feed of a lens with no new item for 14 days, counted from
the later of the day it was added and its last new item, is reported to the
Inbox once per quiet streak and clears when it yields; a feed added less than 14
days ago is never reported; a section whose url moves under the same name counts
as added on the day of the move, while a state row from before urls were kept
keeps its dates; an alert the Inbox did not confirm is sent again next run; a
lens that ran before the feed state existed dates its feeds from its own
candidates lines. Split from test_scout_fetch.py, which the standard's
1000-line limit leaves no room in; the stubs are that file's.
"""

from __future__ import annotations

import shutil

from test_scout_fetch import LENS, Env, quiet_notes


def test_a_feed_with_no_new_item_for_14_days_is_reported_once_and_clears_when_it_yields(
    tmp_path,
):
    # LIS-404: reddit:harness and hn:agents went quiet and nobody heard.
    # gh:a keeps growing; web:b never does.
    e = Env(tmp_path)
    e.lens("harness", LENS.replace("args = web:b", "grows = 0\nargs = web:b"))
    e.run()  # first sighting, 16 Nov: both feeds are added that day
    e.run(F2E_GROW="1", date="2026-11-29")  # gh:a yields on day 13
    assert quiet_notes(e) == []  # web:b is 13 days in: too early

    e.run(F2E_GROW="2", date="2026-11-30")  # day 14: web:b is quiet, gh:a yielded
    [note] = quiet_notes(e)
    assert note.split("|")[:2] == ["scout", "note scout-quiet-harness-web:b-2026-11-30"]
    assert note.split("|", 2)[2] == (
        "scout: feed 'web:b' of lens 'harness' has given no new item for 14 days"
        " (last new item: none since 2026-11-16)"
    )
    e.run(F2E_GROW="2", date="2026-12-01")
    assert len(quiet_notes(e)) == 1  # once per quiet streak

    # web:b yields again: the marker clears; a second streak is reported anew
    e.lens("harness", LENS.replace("args = web:b", "grows = 1\nargs = web:b"))
    e.run(F2E_GROW="2", date="2026-12-02")
    e.lens("harness", LENS.replace("args = web:b", "grows = 0\nargs = web:b"))
    e.run(F2E_GROW="2", date="2026-12-16")
    [first, second] = [n for n in quiet_notes(e) if "web:b" in n]
    assert "web:b-2026-11-30" in first and "web:b-2026-12-16" in second
    assert "(last new item: 2026-12-02)" in second


def test_a_feed_added_less_than_14_days_ago_is_not_reported(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(F2E_GROW="1", date="2026-11-17")
    # a third feed joins on 1 Dec, 15 days after the others
    page = (e.lenses / "harness.md").read_text().rstrip().removesuffix("```")
    web_c = "\n[web:c]\nurl = https://x.test/c.atom\ngrows = 0\nargs = web:c {item.link} {item.title}\n"
    e.lens("harness", page + web_c + "```\n")
    e.run(date="2026-12-01")
    e.run(date="2026-12-02")
    quiet = quiet_notes(e)
    assert [n.split("|")[1] for n in quiet] == [
        "note scout-quiet-harness-gh:a-2026-12-01",
        "note scout-quiet-harness-web:b-2026-12-01",
    ]  # web:c, added 1 Dec, is 14 days off


QUIET_B = LENS.replace("args = web:b", "grows = 0\nargs = web:b")


def test_a_section_whose_url_moves_gets_the_14_days_of_a_new_source_before_a_quiet_alert(
    tmp_path,
):
    # The quiet state was kept by section name alone: a section moved to
    # another feed kept the old feed's added day, so the new feed could be
    # reported quiet after fewer than 14 days. Here web:b, quiet since 16 Nov,
    # moves on 26 Nov; under the old feed's clock it would be reported on 30 Nov.
    e = Env(tmp_path)
    e.lens("harness", QUIET_B)
    e.run()
    e.lens("harness", QUIET_B.replace("/b.atom", "/b-newest.atom"))
    e.run(F2E_GROW="1", date="2026-11-26")
    e.run(F2E_GROW="2", date="2026-11-30")
    e.run(F2E_GROW="3", date="2026-12-09")
    assert quiet_notes(e) == []  # 13 days since the move
    e.run(F2E_GROW="4", date="2026-12-10")
    [note] = quiet_notes(e)
    assert note.split("|")[1] == "note scout-quiet-harness-web:b-2026-12-10"
    assert note.endswith("(last new item: none since 2026-11-26)")


def test_a_feed_state_kept_before_urls_were_recorded_keeps_each_feeds_quiet_clock(
    tmp_path,
):
    # A row of four columns, as the code before urls were kept wrote it, cannot
    # tell whether its url moved since; resetting it would hold back every due
    # quiet alert for 14 days after the deploy. A move after that still counts.
    e = Env(tmp_path)
    e.lens("harness", QUIET_B)
    e.run()
    tsv = e.state / "feeds/harness.tsv"
    rows = [ln.split("\t") for ln in tsv.read_text().splitlines()]
    tsv.write_text("".join("\t".join(r[:4]) + "\n" for r in rows))
    e.run(F2E_GROW="1", date="2026-11-30")
    [note] = quiet_notes(e)
    assert note.split("|")[1] == "note scout-quiet-harness-web:b-2026-11-30"
    assert note.endswith("(last new item: none since 2026-11-16)")
    e.lens("harness", QUIET_B.replace("/b.atom", "/b-newest.atom"))
    e.run(F2E_GROW="2", date="2026-12-01")
    e.run(F2E_GROW="3", date="2026-12-15")
    [_, moved] = quiet_notes(e)
    assert moved.split("|")[1] == "note scout-quiet-harness-web:b-2026-12-15"
    assert moved.endswith("(last new item: none since 2026-12-01)")


def test_a_quiet_alert_the_inbox_did_not_confirm_is_sent_again_next_run(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(date="2026-11-30", NOTE_FAIL="1")
    assert e.notes() == []
    e.run(date="2026-12-01")
    assert len(quiet_notes(e)) == 2
    e.run(date="2026-12-02")
    assert len(quiet_notes(e)) == 2


def test_a_lens_that_ran_before_the_feed_state_dates_its_feeds_from_the_candidates(
    tmp_path,
):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(F2E_GROW="1", date="2026-11-20")  # both feeds yield on 20 Nov
    shutil.rmtree(e.state / "feeds")  # the state a deploy of this change finds: none
    e.run(date="2026-12-03")
    assert quiet_notes(e) == []  # 13 days since 20 Nov
    e.run(date="2026-12-04")
    assert len(quiet_notes(e)) == 2
    assert "(last new item: 2026-11-20)" in quiet_notes(e)[0]


def test_a_legacy_lens_with_no_candidates_lines_is_dated_today_not_from_other_lenses(
    tmp_path,
):
    # Live case behind this: the web lens had a database and no candidates
    # lines, while another lens's files went back to 16 Nov.
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(F2E_GROW="1", date="2026-11-17")
    e.lens("web")
    e.run(date="2026-11-18")  # web is caught up: database, no candidates lines
    shutil.rmtree(e.state / "feeds")
    e.run(date="2026-12-01")
    assert [n for n in quiet_notes(e) if "scout-quiet-web-" in n] == []
    e.run(date="2026-12-15")
    assert len([n for n in quiet_notes(e) if "scout-quiet-web-" in n]) == 2
